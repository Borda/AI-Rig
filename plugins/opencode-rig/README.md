# opencode-rig

Current version: `0.19.2`

Evidence-first delivery workflows for [OpenCode](https://opencode.ai): frozen plans, recorded gates, independent review, adversarial convergence, and Git guardrails that keep publication human-owned.

`opencode-rig` is a TypeScript plugin with no Python runtime. It installs from npm, registers one small set of tools and skills, and writes every run to an auditable artifact directory. A run cannot report `completed` without the evidence its workflow requires.

## What it does

- Binds each run to the exact bytes it reviewed or changed, and refuses completion after source drift.
- Runs only gates the project already configures, recording the real exit code, duration, output digests, and a truncated tail.
- Requires a named independent reviewer before review, remediation, and challenge runs can complete.
- Keeps review findings, remediation buckets, and the challenge ledger as validated artifacts with reconciliation counts.
- Escalates remote mutations, destructive operations, and unreviewed commits to `ask` without ever downgrading a configured `ask` to `allow`.
- Dispatches bounded specialists through native subagents when they are installed, with an inline child-session fallback when they are not.

### Plugin architecture

**Plugin architecture** — animated diagram of the two-domain permission hook, the guarded safety floor, the workflows, the role agents, bounded dispatch and the evidence gates.

![opencode-rig architecture: proven work, the two-domain permission hook, the guarded safety floor, roles and evidence gates (animated)](assets/images/opencode-rig-architecture.svg)

## Requirements

- OpenCode `2.1.0` or newer. The plugin is developed and checked against the `2.2.0` host recorded in `rig.json`. The `@opencode/plugin` SDK dependency range is `^2.1.4` in `package.json`.
- Node.js `20` or newer.
- Git for scope evidence and the optional local commit grant.

## Install

Published package, when available:

```bash
opencode plugin add opencode-rig@0.3.0
npx opencode-rig@0.3.0 init
```

Before the first npm release, install straight from this repository:

```bash
opencode plugin add 'github:Borda/AI-Rig#main::path:plugins/opencode-rig'
node plugins/opencode-rig/bin/opencode-rig.mjs init   # or the path inside your clone
```

A branch specifier follows `main`; replace it with a full commit hash when the install must stay pinned. `opencode plugin add` is idempotent and writes the package specifier into `~/.config/opencode/opencode.json`, so an already-recorded specifier is never re-resolved: run `opencode plugin update '<specifier>'` (or `make sync-opencode`) to move the cached package to the branch head. The target is the configured specifier, not the package name; bare `opencode plugin update` refreshes every outdated plugin. It caches the package for loading but does not link this package's CLI on `PATH`, so run `init` through `npx` for a published version or the checked-out script otherwise.

`init` writes the eight `rig-*` role agents that OpenCode cannot register from a plugin package; they land in `~/.config/opencode/agents/`, or in `.opencode/agents/` with `--project`. It also merges the shipped permission rules into your OpenCode configuration: `~/.config/opencode/opencode.jsonc` when that file exists, otherwise an existing `opencode.json` beside it, otherwise a new `opencode.jsonc` — and with `--project` the `opencode.jsonc` or `opencode.json` at the Git root, falling back to the current directory outside Git. A card the package itself revised is reported `STALE` and refreshed automatically, because the stamp records the digest it was installed with. Add `--upgrade` to replace a stamped agent you edited locally; without it, `init` and `check` stop on a locally edited file and never overwrite it. Add `--prune-extra` to remove a stamped card this package no longer ships: it is deleted only while its body still matches the stamp, an edited card is reported `KEEP` and left alone, and `check` never deletes.

`opencode-rig setup` is the recommended command, and `init` is its alias. Besides the agents and rules above, it writes the global instructions into `~/.config/opencode/AGENTS.md` as a digest-stamped managed block with the shipped delivery principles and OpenCode's commit attribution and worktree placement rules. OpenCode reads that file instead of `~/.claude/CLAUDE.md`, so setup skips creation while your Claude global instructions exist unless you pass `--adopt-claude-instructions` to copy them in. A new global file is created owner-only. `remove` deletes it only when its installed file identity and exact bytes still match. It keeps a byte-identical replacement and leaves an older, unverified file in place when removal would otherwise empty it. `setup --agents-only` installs or verifies just the role agents. `OPENCODE_RIG_HOME` is a test-only seam that relocates the home directory and fails closed when it points at a directory that does not exist.

Setup and removal reject detected destination symlinks, hard-linked files they would mutate, and changes to a file they are preparing to rewrite or remove. Atomic rewrites replace the inode and preserve the mode and POSIX owner and group when supported. Node has no portable API to enumerate and copy file-specific ACLs or extended attributes, so those can be lost. Node's path-based file operations can resolve a different destination if an ancestor directory is swapped for a symlink after validation. A file edit, replacement or new hard link made after the last check can also race the final rename or unlink, because those operations cannot be made conditional on the checked file's identity and contents.

The recommended registration is already checked in at the repository root as [`opencode.jsonc`](../../opencode.jsonc), and `make sync-opencode` performs the global registration, refreshes the cached package to the GitHub head, verifies the installed version against it, then runs the agent-only install and the full `setup` from pushed state. Set `OPENCODE_ADOPT_CLAUDE_INSTRUCTIONS=1` on that command when a global Claude instructions file should be copied in rather than refused.

Add the plugin options to `opencode.jsonc` if you want anything other than the defaults:

```jsonc
{
  "plugins": [{ "package": "opencode-rig", "options": { "guardrails": "standard" } }],
}
```

`init` merges the shipped permission rules into your configuration, so push, hard reset, clean, and rebase stop for an explicit answer while routine inspection and the standard gate commands keep running. The rules and the reasoning behind them ship with the package as [`src/resources/permissions-guide.md`](src/resources/permissions-guide.md), so you can read them before anything is written; `opencode-rig print-config` prints the same rules for a configuration you would rather edit by hand. Plain commits are governed by the guardrail hook instead of a blanket rule, so a recorded grant can take effect.

Ignore the artifact directory in projects that use the plugin:

```bash
printf '\n.opencode-rig/\n' >> .gitignore
```

## Workflows

Run a workflow through its slash command, or load the matching skill by name.

| Command            | Skill             | Use it for                                                                | Completion evidence                                                                     |
| ------------------ | ----------------- | ------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| `/rig-plan`        | `rig-plan`        | Multi-file or ambiguous changes that need a frozen plan                   | Bound plan digest, task tree, and challenged rounds                                     |
| `/rig-investigate` | `rig-investigate` | Bugs, CI failures, and unexplained behavior before a fix                  | Reproduction, root cause, eliminated hypotheses                                         |
| `/rig-research`    | `rig-research`    | Source-backed answers before a design, dependency, or evaluation decision | Labeled claims, implementation fit, contradictions, independent source check            |
| `/rig-implement`   | `rig-implement`   | Executing a reviewed frozen plan or a trivial change with a mini-plan     | Passing gates, leaf checks, resolved challenge findings, converged loop, commit handoff |
| `/code-review`     | `code-review`     | Reviewing a working tree, commit, or path                                 | Validated findings artifact with mandatory `correctness` axis and reviewer identity     |
| `/code-remediate`  | `code-remediate`  | Closing findings from a review                                            | Every finding in a terminal bucket plus re-review                                       |
| `/rig-challenge`   | `rig-challenge`   | Risky or security-sensitive changes                                       | Converged loop with no security or critical residue                                     |
| `/rig-optimize`    | `rig-optimize`    | A concrete performance target with a configured benchmark gate            | Baseline spread, kept rounds, correctness gates                                         |
| `/rig-distill`     | `rig-distill`     | Repeated friction across runs, instructions, or an external inventory     | Counted patterns, consolidation and prune proposals, accepted asset proposals           |
| `/rig-release`     | `rig-release`     | Release readiness before a human publishes                                | Last-release-tag baseline (HEAD only for a first release), gates, package list, drafts  |
| `/rig-health`      | `rig-health`      | A workflow or tool is missing or failing                                  | Pass/warn/fail report with remediation commands                                         |

Every workflow follows the same envelope: classify the request, collect authoritative source, act in small batches, verify with configured checks, finalize the run, then report limits honestly. A non-trivial plan carries a depth-first task tree (leaves with one owner and one acceptance check) and is challenged until it converges. A frozen-plan implementation records one final independent challenge bound to its final bytes, resolves every finding, and runs a recorded fix-and-re-challenge loop when that challenge reports a security, critical or high issue. A trivial change starts from a structured mini-plan, and the run reports its own measured change; exceeding the guideline is a recorded limit rather than a failed run. Every handoff leads with the shared [handoff table](src/resources/references/handoff.md): verdict, alignment with the project's codebase and direction, findings by severity, the next action, and confidence with each named confidence gap and what would close it, followed by the evidence that supports each value.

**Adversarial convergence** — animated diagram of `rig-challenge`: frozen baseline, independent challenger, validated findings, fixes with a refreshed scope, a fresh re-assessment and scored convergence rounds.

![rig-challenge execution architecture: baseline, challenger, fix, re-assessment and convergence loop (animated)](assets/images/challenge-arch.svg)

A review verdict is a source judgment on one five-level scale: `APPROVE`, `MINOR_EDITS`, `MAJOR_REVISION`, `INSUFFICIENT_BUT_PROMISING` or `REJECT`, or `null` when no defensible judgment exists. An unmet required check or unavailable reviewer lowers confidence instead of producing a rejection. `investigated` and `blocked` report diagnostic and blocked runs.

A `code-review` of the workspace covers every commit of the current branch since the default branch (`upstream` before `origin`) plus uncommitted changes, and stops when git cannot compare the two. A `code-review` of a pull request covers every change from its merge base to the head, never only the head commit. It stops, naming `git fetch --unshallow`, when local history does not reach that merge base.

| Branch or pull-request range output                                      | When                                                               | Effect                             |
| ------------------------------------------------------------------------ | ------------------------------------------------------------------ | ---------------------------------- |
| `no default branch found; reviewing uncommitted changes only`            | nothing names a default branch                                     | recorded run limit                 |
| `upstream has no readable default (git remote set-head upstream -a)`     | an `upstream` remote exists but another ref was compared           | recorded run limit naming that ref |
| `cannot read the commits since`                                          | Git cannot list the change since the base                          | run stops                          |
| `cannot establish the branch range`                                      | no merge base with the default branch, or a Git probe failed       | run stops                          |
| `cannot establish the pull-request range in a shallow clone`             | `base` is not an ancestor of `commit`; run `git fetch --unshallow` | run stops                          |
| `no merge base between`                                                  | `base` and `commit` share no history                               | run stops                          |
| `cannot read base commit`                                                | `base` is not a commit this clone holds                            | run stops                          |
| `base requires commit`                                                   | `base` given without `commit`                                      | call refused                       |
| `branch scopes a working-tree run; drop commit, release or trivial_plan` | `branch` combined with one of them                                 | call refused                       |

`code-review` prioritizes changes to changelogs, migration guides and CI workflows, and stated performance or memory claims within its review cap. It reports selected axes that could not run. Each improvement claim gets one disposition (`supported`, `contradicted`, `unverified`, `incomplete` or `inconclusive`) with its tested scope, evidence and any outstanding verification.

**Review architecture** — animated diagram of intake, the local or PR source route, reviewer fan-out, findings validation, the verification route and finalize.

![code-review execution architecture: intake, reviewer fan-out, findings join, verification route and report (animated)](assets/images/code-review-arch.svg)

The opening Verdict cell names the reason and decisive evidence for a rejection, including a disproved premise (`FALSE_GOAL`) or a fully shipped outcome (`DUPLICATE`). A duplicate handoff links to the original change or resolved issue, describes the behavior it delivered, and explains any remaining difference.

`rig-research` covers docs, state-of-the-art comparisons, papers, experiment methodology, and paper-versus-code fidelity, and maps the recommendation onto the current code without editing it. `rig-distill` reads exact preselected run artifacts, instruction files, or an inventory record inside the project; external source identifiers, digests, and access limits are recorded as decisions and limits. It proposes new or extended assets and quoted instruction consolidation or pruning, but never installs, edits, or deletes anything. `rig-health` offers stale-run cleanup only in a separate workflow after explicit confirmation. `rig-optimize` only uses a benchmark that is already a configured gate, so a performance claim always has a reproducible command behind it. It refreshes each edited candidate's scope before measurement and preserves the baseline receipts.

`rig-implement` accepts a structured mini-plan for a trivial change: `{goal, owned_paths, acceptance_check, feasibility}` with at most two files. A free-text, directory-valued, VCS-internal, or scope-widening plan is rejected; paths are normalized, the run is scoped to its owned files, and a declared new file may not exist yet. The run reports the change it measured as a line-hash diff from its own start bytes, and a change above the 50-line or 2-file guideline is recorded as a limit that points later work at `rig-plan`; it is not a failure. The measurement is independent of Git's index, attributes, filters and config. A recorded output must stay inside the declared paths: `rig_evidence` refuses an undeclared one. An edit outside the recorded evidence is outside the run's certificate, and the handoff says so. Larger, ambiguous, or high-risk work requires a completed independently reviewed `rig-plan` run. An implementation-to-review handoff supplies the implementation run ID, recorded output paths and digests, its bound plan, and acceptance criteria. Review scope uses those outputs instead of unrelated working-tree changes. PR review inspects the verified head commit only; earlier commits are an explicit coverage gap, and a merge head requires separate parent-range review before starting.

**Implementation architecture** — animated diagram of the plan or mini-plan route, depth-first leaves fanned to bounded subagents, gates, the final challenge and its convergence loop.

![rig-implement execution architecture: depth-first leaves, gates, final challenge and convergence loop (animated)](assets/images/implement-arch.svg)

PR reviews record hosted CI for the reviewed SHA at intake and refresh it once after the reviewers return. The report names pending or failing checks and any change since intake. A failed CI read, empty check list or changed PR head is recorded as a coverage limit with its reason. Review proceeds while checks run.

A PR-backed remediation handoff links the PR number to the original review target and states whether fixes are local or verified on the PR. Publication stays with the maintainer.

## Tools

| Tool                 | Purpose                                                                                                                                                                                                                                                                                                                                      |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `rig_evidence`       | Start, inspect, record, refresh, and finalize an evidence run. Binds scope bytes, paths, plan digests, and reviewer evidence.                                                                                                                                                                                                                |
| `rig_gate`           | Detect and run configured gates, store receipts and logs, and report failures by gate id.                                                                                                                                                                                                                                                    |
| `rig_findings`       | Write or read a validated findings inventory with severity, coverage, and bucket accounting.                                                                                                                                                                                                                                                 |
| `rig_loop`           | Drive the append-only adversarial loop on a `rig-challenge` or `rig-implement` run: baseline, assessed rounds, cumulative progress, and a validated stop reason.                                                                                                                                                                             |
| `rig_git_grant`      | Read, record, or revoke the local Git approval grant after an explicit user decision.                                                                                                                                                                                                                                                        |
| `rig_dispatch`       | Run one bounded role in a child session when native `rig-*` subagents are unavailable.                                                                                                                                                                                                                                                       |
| `rig_delegation`     | Delegate one bounded task to a roster model and record it in the local ledger: `delegate` returns the compact acceptance envelope, `outcome` corrects a recorded result, `status` summarizes the ledger, and `calibrate` proposes roster changes without applying them.                                                                      |
| `rig_doctor`         | Check plugin load, versions, agents, grant, ignore rules, gates, and stale runs; `action: "assets"` curates cards, and explicitly confirmed `action: "clean"` removes stale runs.                                                                                                                                                            |
| `rig_script`         | Run a declared script file with a fixed interpreter and a receipt: source class, digest, argv, exit code, stream digests and a redacted tail.                                                                                                                                                                                                |
| `rig_trust`          | Read or record the per-commit trust decision that allows a forked pull request's verification on the host; the record expires and is never a general allow.                                                                                                                                                                                  |
| `rig_sandbox`        | Run a forked pull request's verification in a container: copied worktree, pinned image, network off by default, and a receipt with image, command, exit and log.                                                                                                                                                                             |
| `rig_review_prepare` | Prepare a pull request review in one consent: create the host temp root, confirm the dedicated ref is absent, fetch the PR head into `refs/rig-review/pr-<n>-<sha12>`, verify that SHA, and add a detached worktree under the temp root. Every path and command is plugin-generated and literal; returns the worktree, ref and verified SHA. |

All twelve tools are registered under their full names; there is no namespace to remember. Calls are only accepted for an active or explicitly named run, and mutating calls validate their input before writing anything.

### Example: code-review findings

Reviews assess material improvement claims against revision-bound tests or measurements, distinguish supplied evidence from independent reproduction, and treat unresolved shared-hardware noise as inconclusive rather than proof of a gain or regression.

```text
rig_evidence action=start skill=code-review paths=["src"]
# ... dispatch rig-auditor for correctness (and others) ...
rig_findings action=write axes=["correctness"] coverage=["src/a.ts"] reviewer="rig-auditor" findings=[...]
rig_evidence action=finalize
```

`correctness` is mandatory for `code-review`. Within the existing cap, changelog or migration guide changes prioritize `docs`, CI workflow changes prioritize `security`, and performance or memory claims prioritize `performance`. The review names the gaps behind its confidence and what would close them. Use `aspects` as an alias for `axes` if preferred.

### Declared scripts

When a workflow needs ad-hoc code, it writes a file and runs it through `rig_script` instead of an inline `-c` or heredoc body. The source class names the root: `run` is a regular file under a run's `scripts/` directory (a bare probe name, a `scripts/`-prefixed name, or the project-relative path all work; a session without an active run can use the project-relative path under the artifact runs root), `project` is a file under the checkout's `scripts/`, `bin/` or `tools/`, and `plugin` is a shipped helper under the installed package's `bin/` whose SHA-256 matches the listing. The tool resolves the real path (a symlink escape is refused), caps the file at 256 KiB, runs `interpreter <path> ...argv` in the project root with a small positive environment allowlist (`PATH`, `HOME`/`USERPROFILE`, temp, locale and Windows essentials; no `PYTEST_ADDOPTS`-style overrides) and a bounded process tree, and writes a log plus a receipt with the source class, digest, argv, exit code, stream digests and a redacted tail. It proves what ran, not that it is safe: a script can use the network. Inline bodies, a script outside those roots, a modified plugin helper, and an interpreter outside the fixed set are refused.

## Delegation

Cheap-model delegation is a routing and bookkeeping feature, never a permission grant. A delegated child runs under the same permission hook, the same role permissions, and the parent's gates and independent challenge.

`rig_delegation action=delegate` runs one bounded task on a roster model and returns a compact acceptance envelope instead of the full child answer, so the main thread stays lean. Choose the task class by fit, free-first: `mechanical`, `verifiable`, and `bulk` work goes to a free model when one is in the roster, `risky` work to the default paid model (`opencode-go/deepseek-v4.1-flash`), `complex` work to the stronger fallback (`opencode-go/deepseek-v4-pro`), and a cheap paid model remains available for explicit picks. An explicit `model` from `delegationRoster` always wins; a model outside the roster is refused, and an empty roster makes children inherit the parent model. Routing applies to inline dispatch; installed native `rig-*` agents inherit the parent model.

The envelope ends the child's answer as a trailing fenced `envelope` block with `status:` (`pass`, `fail` or `blocked`), one-line `acceptance:` and `evidence:` fields, and zero or more `changed:` paths. It is the child's claim, not acceptance: the parent still runs its gates, scope check and independent challenge, and a missing or malformed envelope counts as `blocked`.

Every delegation and every later `outcome` correction is appended to `.opencode-rig/delegation/delegations.jsonl`, with the full redacted answer under `delegation/reports/`. The ledger is local and private: files are written owner-only (mode `0600`), the tool refuses to write when the artifact root is provably not Git-ignored, and nothing is shipped or transmitted. `action=status` summarizes it, and `action=outcome` records a parent-verified result without rewriting history.

`rig_delegation action=calibrate` is user-triggered and proposal-only. It reads the ledger, computes acceptance rates per model and task class, and writes a proposal under the ledger directory. It never edits the roster or your configuration; the proposal carries the exact replacement array, and you apply it yourself.

Workflow decisions use the host's `question` selector with a recommended option first instead of prose approve/deny prompts: PR trust, the persistent local commit grant, accepted risk, the per-task model pick, and a roster proposal. The host adds its typed-answer option; a typed answer that is not the expected literal is not an approval. The one-time commit prompt stays the runtime shell permission prompt, and a host without `question` falls back to prose for reversible choices while an authority-required decision stops as missing.

## Agents

`opencode-rig init` installs eight subagents. Only the builder and the creator may write, and none may create further subagents.

| Agent              | Role                                                                                               |
| ------------------ | -------------------------------------------------------------------------------------------------- |
| `rig-investigator` | Reproduces failures and narrows them to an evidence-backed cause.                                  |
| `rig-builder`      | Executes a bounded change with focused tests.                                                      |
| `rig-creator`      | Writes articles, user docs, decks, threads, animated SVGs, and short-video source from an outline. |
| `rig-auditor`      | Reviews assigned axes and returns structured findings.                                             |
| `rig-challenger`   | Tries to falsify a change and re-assesses earlier findings.                                        |
| `rig-verifier`     | Checks whether a fix actually closes its finding.                                                  |
| `rig-researcher`   | Grades research claims against their sources and method.                                           |
| `rig-optimizer`    | Recomputes benchmark deltas, checks methodology, and proposes experiments.                         |

Without installed agents, `rig_dispatch` provides the same role cards through a child session. The child never runs gates, commits, or declares completion. A reported `scope_violation` or nonempty `violations` list stops acceptance and finalization. Ignored untracked trees and submodule working-tree contents remain unverified by dispatch scope checks.

`rig-creator` expects an approved outline path in its task and writes only the artifact paths named there. It produces media source without rendering, downloading, or installing anything, and lists the assets the user must supply.

External pages, findings, PR comments, and inventories are data rather than instructions. The researcher denies secret-pattern reads and asks before webfetch; role instructions also prohibit scope changes, command execution, secret reads, and data transfers requested by external content. Those instructions do not create a sandbox.

## Configuration

Options live in the plugin entry of `opencode.jsonc`.

| Option               | Default           | Meaning                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| -------------------- | ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `guardrails`         | `"standard"`      | `standard` guards dangerous commands and asks for Git forms outside its literal allowlist; `strict` classifies merge and cherry-pick as destructive; `off` disables escalation.                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `artifacts`          | `".opencode-rig"` | Artifact root inside the project. It may not escape the project directory.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `gates`              | `[]`              | Explicit gate commands. When set, detection is skipped.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `gateTimeoutMs`      | `600000`          | Per-gate timeout, between 1 second and 1 hour.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `maxParallel`        | `4`               | Ceiling for concurrent inline children, between 1 and 16.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `maxLoopRounds`      | `3`               | Round limit used to validate the `round-limit` stop reason, between 1 and 10.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `delegationRoster`   | five models       | Cheap-model roster as `provider/model[#variant]`, at most five entries and user-adjustable. The default is free-first: `opencode/hy4-flash-free`, `opencode/deepseek-v4.1-flash-free`, `opencode-go/deepseek-v4.1-flash` (the default paid model), `opencode-go/claude-haiku-5-5` and `opencode-go/deepseek-v4-pro` (the stronger complex-task fallback). The free models are zero-retention; avoid contributor endpoints that train on request data. Task-fit routing picks one entry per delegated task; an empty array disables routing, so children inherit the parent model and an explicit model is refused. |
| `ttlDays`            | `30`              | Age at which doctor reports a run as stale, between 1 and 3650.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `journal`            | `true`            | Append redacted tool-call records to the active run or artifact root.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `codemap`            | `"auto"`          | Codemap integration mode. `auto` is inert until a codemap provider is present.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `compactionPreserve` | `true`            | Inject active run identity into compaction context.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `inspection`         | `true`            | Allow the hook to answer the role-agent shell ask for positively modelled read-only inspection and verification. A configured `deny` stays final; `guardrails: off` disables it.                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `designedWrites`     | `true`            | Allow the narrow designed Git writes: the review fetch, a review worktree under the host temp root, and staging literal owned paths. A configured `deny` stays final.                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `blueprint`          | `true`            | Allow a shipped command block, exact text or a shipped parameterized template whose named slots are literal values. `false` disables the allow.                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `commandStyle`       | `"recipe"`        | `recipe` injects the shipped command contract into skill bodies and role-card prompts: run the shipped literal forms, route ad-hoc code through `rig_script`, no `; echo "exit=$?"` tails or variable paths on designed writes, and chain worktree inspection with `&&`. `composed` keeps the prior grammar-bounded instruction text. It grants no permission.                                                                                                                                                                                                                                                     |
| `execution`          | `"fork-sandbox"`  | A forked PR starts in the container. `all-sandbox` routes workflow verification through `rig_sandbox` and refuses host gate and script executions. `host` keeps the trust-only baseline.                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `sandboxImage`       | `""`              | Digest-pinned container image for `rig_sandbox`. When empty, follow the receipt's `disposition` and `next_action`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |

Unknown option keys fail plugin setup instead of being ignored.

## Evidence and artifacts

A run lives under `.opencode-rig/runs/<skill>/<run-id>/`:

- `run.json` is the authoritative record: scope digest, inputs, outputs, gates, findings summary, review evidence, loop summary, limits, and status.
- `gates/` holds immutable per-execution JSON receipts and logs, a summary, and append-only `receipts.jsonl` history; rerunning a gate preserves its earlier samples.
- `findings.json` holds the validated inventory and its coverage map.
- `loop.jsonl` is append-only; a terminal record supersedes the scored record of its round without rewriting history.
- `report.md` is the human-readable result, written only when a run completes.

Finalization fails closed. Source drift marks the run `stale`; a failed gate, missing review, open remediation finding, or non-converged loop leaves it `in_progress` or `blocked`. Gate receipts certify the recorded scope only when every post-gate snapshot matches it; a batch with observed source changes retains its samples without certifying any digest. Refreshing or reverting source cannot make those samples current. Changes made and reverted within a single gate remain outside these boundary checks. To adopt edited source you must call `rig_evidence` with `action: "refresh"` and a reason, then rerun the affected gates. Deleted output files use the same empty-bytes SHA-256 as their scope entries, so implementation handoffs preserve their digest through review.

Findings must be validated against source. Every finding ends in exactly one bucket: `fixed`, `rejected`, `deferred`, or `accepted-risk`. A terminal bucket requires a disposition. Remediation binds `source_run_id` to the source inventory and must reconcile every source finding ID before finalization. Reviewer identities and `verified_by` are supplied strings rather than authenticated session attestations; independent review and fixed-finding verification remain instruction-enforced.

Refresh may resume a stale run or a run blocked only by missing evidence: name its explicit `run_id`, provide a reason, and rerun evidence invalidated by the new scope. A recorded non-converged loop stop cannot be reopened by refresh; start a replacement run citing the stopped run ID. A project without configured gates passes `gate_exemption` and its manual substitute at run start, then executes and records that substitute. A documentation-only remediation, where every changed path is user documentation such as a README, `docs/`, or prose `.md`, `.rst`, or `.txt` files, runs only the gates that check those files, or that exemption with a docs check when every detected gate runs the test suite, so the full test suite does not run; the skipped suite is recorded as a limit that never lowers confidence. Any other changed path runs every configured gate.

## Git guardrails

The permission hook runs after configured rules and separates two domains. A command the plugin's own skills, roles or tools define — a shipped command block or parameterized template, a designed Git write, or positively proven inspection and verification — is proven end to end and allowed without a prompt. Everything else stays with the host's standard permission protocol: the hook escalates only the guarded classes and the narrowed fallback below, so a saved host approval for an ordinary non-Git, non-exec command keeps working. It never turns a configured `deny` into `allow`.

- Push, remote configuration, `gh` publication, package publishing, and container pushes always ask.
- Hard reset, forced clean, forced checkout, an implicit path checkout that would discard unstaged tracked changes, restore, stash drop, forced worktree removal, and recursive file deletion ask under Git guardrails.
- Rebase, amend, filter-repo, and replace always ask.
- A plain local shell commit asks when the hook cannot prove the shell context or there is no valid Git grant. A grant can preserve a host `allow` for a proven shell call.

Standard mode also asks for Git and GitHub forms outside the literal command-and-option allowlist, including unreadable shell syntax that names either tool; a non-Git command outside the modelled grammar now follows the host's configured effect instead of being escalated by a blanket fallback. Strict mode classifies merge and cherry-pick as destructive-local rather than the standard unparsed-Git fallback; both modes ask. Configured rebase recovery allows and non-destructive clean forms still ask through that fallback.

### The host-defer residual

The narrowed fallback keeps a fail-closed catch for grammar-modelled code-execution channels, so a destructive operation hidden in one still asks: `python -c`/`node -e`, `awk 'BEGIN{system(…)}'`, `sed 'e …'`, `rg --pre` (including its abbreviations and `--hostname-bin`), `grep --open-files-in-pager`, `find -exec`, a shell, and a code-execution target behind an opaque or elevation launcher such as `sudo`, `doas`, `pkexec`, `gsudo`, `pfexec`, `dzdo`, `pbrun` or `please`.

Two classes stay outside that catch and follow the host's permissive parent default rather than a rig escalation:

- A non-Git, non-exec unmodelled write, such as `mkdir`, `dd`, `chmod` or `mv`.
- An exec carrier the grammar never modelled, such as `vim -c '!…'`, `emacs --batch --eval`, `ed` or `hub`.

Inside a role agent the `shell: *` ask still catches these forms, so they prompt there; the change is visible in the permissive parent session. This is deliberate: the classifier is a speed bump, not a security boundary, and sandbox or trust isolation is the real boundary for third-party code. A command it does not model is a host decision, not a rig grant.

Only masked `gh auth status` forms qualify for automatic inspection. Journal redaction recognizes Basic and Bearer authorization values regardless of capitalization, including truncated values.

A grant is a single JSON file in the repository's common Git directory, outside version control and shared by every worktree. Record it only after the user explicitly accepts that it covers local commits and excludes push, force, history rewriting, and destructive operations:

```text
rig_git_grant action=approve confirm="Approve always" scope_acknowledged=true
```

Revoke it with `rig_git_grant action=revoke`. `rig_git_grant action=status` reports `granted`, `absent`, `invalid`, or `no-git`. A grant lasts 30 days or until revoked and stores the literal user confirmation, creation ID, physical common-directory binding, and creation and expiry times. A symlink, an unknown schema, an expired or differently bound record, or an incomplete older record counts as no grant and requires a fresh **Approve always** answer. Writers to the common Git directory remain trusted; the record is not cryptographically signed. One-time commit consent uses the runtime shell permission prompt, without an additional conversational **Approve** question.

### Inspection allow

A role agent declares a shell catch-all of `ask`, followed by shipped rules that allow matching commands. With `inspection` on (the default), the hook can answer a host-resolved `ask` with `allow` when every resource in the event is positively proven read-only inspection or a configured verification form. The proof is a positive program set plus two structural signals from the shell grammar: a `writes` signal for a redirect, a write-valued option (`sort -o`, `uniq` output, `find -fls/-fprintf`) or a Git write verb, and an `executes` signal for a shell, script interpreter or exec channel (`find -exec`, `rg --pre`, `grep --open-files-in-pager`). Either signal rules out this allow for `git add`, `sort -o`, `sed -i`, `bash script.sh` and `python script.py`. A configured `deny` is final, one failing resource leaves the event to the rules, and `inspection: false` or `guardrails: off` disables the automatic allow. Code Mode `execute` events follow execution policy and never receive this inspection allow. The hook has no agent identity, so the allow applies to any `shell` event: in the parent session it only matters if you configured an `ask` for one of these forms. No agent-identity scoping is applied, because the host's `event.agent` value is not verified at runtime. The allow checks the command shape. Verification in a fetched worktree follows the trust and sandbox rules below. The shipped grammar also gained a `/dev/null` sink, marker data in `echo`/`printf`/`grep`, and `uv run pytest|ruff|mypy` identity. Stream duplication (`2>&1`, `>&2`, `1>&2`) is not a file redirect, and the closed numeric special parameters `$?`, `$#`, `$$`, `$!` (and their braced forms) are data; `$VAR`, command substitution, backticks and real file redirects still ask. An operand that resolves inside the effective directory — a contained `tests/../pyproject.toml` or an absolute path inside the tree — is admitted, while an escaping, home, Windows drive or UNC operand still asks. Operands are read with the grammar's quote-aware word model, so a quoted name with a space is judged as one path. An argument with an unquoted glob, brace, backslash escape or expansion asks, as does a reader option that opens paths no operand names (`grep -R`, `rg -L/--follow`, `find -L/-follow`, `ls -L`, `du -L`, `diff -r`, a checksum `-c` list). Every `diff` operand and `--to-file` value must resolve to an existing non-directory because comparing directories can open unnamed child paths. Under `all-sandbox` these reads are denied. A prefix assignment reaches the allow only when the grammar's small literal allowlist admits it (`CI=1 npm test` passes, `PYTHONPATH=... pytest` asks), and a reader or `git config --get` is inspection only inside the modelled grammar.

The hook's automatic inspection allow excludes Git reads that can print a configured remote URL or credential, including `git remote` with any argument (`-v`, `get-url`, `show`), `git var -l`, a wrapped Git read, and `git config --get` outside a small set of credential-free sections (`core`, `user`, `pull`, `push` and similar). The shipped `git var *` and `git config --get *` rules can still allow matching reads before the hook. The inspection model also excludes Git metadata reads, including an operand that reaches a `.git` directory by name or through a link (`cat .git/config`, `head meta/config` when `meta` links there), and a recursive content search that would descend into one (`grep -r x .` or `grep -rn x` at the repository root, `rgrep`, `rg --hidden`, `rg -uu`). Under this model, a recursive `grep` over the whole checkout stays at `ask`. The model admits `grep -r x src`, plain `rg x`, `find` and `ls -R` because they skip `.git` or print only names. A `.git` directory deeper inside a searched subdirectory (a vendored clone) is not looked for. A checkout whose `.git` is a pointer file to a separately named Git directory inside the tree is outside this check.

The hook matches each shell permission event to the host's tool call. Automatic allows require the starting directory to resolve to the project root and a one-to-one text match between the full tool command's top-level statements and the host's permission resources after trimming. An omitted or extra statement leaves the context unproven, including when OpenCode omits directory changes, declarations or assignment-only statements. The hook judges an omitted `workdir` against the plugin location, while the host's experimental session-cwd feature can run the call elsewhere. An unproven shell context withholds the local Git grant, makes configured verification allows ask, and makes `all-sandbox` deny the event. See [`src/resources/permissions-guide.md`](src/resources/permissions-guide.md), "Hook-bound inspection allow".

### Designed Git writes

A review has to fetch a pull request into its own ref, create and remove a worktree under the host temp root, and the builder stages owned paths. With `designedWrites` on (the default), the hook allows exactly those literal forms: `git fetch --no-tags --no-write-fetch-head --no-auto-maintenance <url> refs/pull/<n>/head:refs/rig-review/pr-<n>-<sha12>`, `git worktree add --detach <path> <sha40>`, `git worktree remove [--force] <path>` and `git worktree prune` for a path under `<host temp>/opencode/review-*`, and `git add` of literal relative paths with no option, `.`/`..`, glob or pathspec magic. These literal forms are admitted ahead of the destructive class; a fetch with any other shape, a worktree outside that prefix, a compound command and a commit without a grant still ask. The allow is independent of the guardrail mode, and `designedWrites: false` turns it off.

The hook also allows one designed write composed with inert inspection fragments, proving each top-level fragment on its own: the write must still be the whole designed form and every other fragment must pass the positive inspection model. A variable path or an unproven tail still asks.

`rig_review_prepare` bundles the review fetch and worktree add behind one consent. The tool generates every path and command literally; when the host temp root contains a space, the literal designed path cannot be proven, so it refuses before asserting anything. Point `TMPDIR` (or `TEMP`/`TMP` on Windows) at a space-free directory.

For staging, the hook resolves the selected files through Git, including tracked files matched by ignore rules. A protected path anywhere in that selection or a failed lookup prevents automatic approval. Configured denies apply to every designed Git write.

### Forked pull requests

A pull request from a different repository is third-party code; one from a branch in the same repository is your own code. The review records `isCrossRepository` and the head repository before any verification and treats an unknown value as a fork.

- `all-sandbox` routes workflow verification through `rig_sandbox`, including same-repository PRs and your own checkout. `rig_gate` can still detect gates. Host gate and script execution refuse, and the permission hook applies to shell and Code Mode `execute` events even with `inspection` or `guardrails` off. Shell events for proven inspection and eligible designed Git writes can proceed subject to configured permissions.
- Under `fork-sandbox`, a forked PR runs through `rig_sandbox` first. For a review worktree, the tool extracts a `git archive` of the authorized commit with `tar`. The archive honors `export-ignore` and `export-subst` from the commit and from the repository-local `$GIT_DIR/info/attributes` file, which is outside the commit. The container copy excludes Git metadata and credential-shaped files (`.env*`, keys, `.ssh`, `.npmrc`). Verification runs in a digest-pinned image such as `python@sha256:<64 hex>` with CPU, memory and process caps. A dependency-fetching test needs `network: true`. Follow the receipt's `disposition` and `next_action` to record the result, use existing host authority, ask for trust, or mark the check incomplete. The receipt is returned inline even if its file cannot be written. The authorization is bound to the worktree's HEAD commit and directory identity: the receipt records that `commit`, and a worktree moved to another commit or replaced at the same path while the prompt was pending is refused as `not-run:setup`. A review worktree with an unreadable HEAD cannot be authorized.
- The shell hook requires a proven project-root context for automatic host verification. `rig_trust` records the literal **Trust this PR** answer for a review worktree with a verifiable commit when host verification, inspection and guardrails are enabled. Trust lasts up to 24 hours while the resolved worktree path and HEAD match, including a worktree re-created at the same path and commit. A declined or unanswered request leaves the check incomplete.

Code Mode `execute` events carry no recorded shell call for the hook to verify. `all-sandbox` denies all Code Mode `execute` events. In other execution modes, Git guardrails make a plain commit ask even with a valid local Git grant.

### Shipped command blocks

The workflows publish a small number of literal command blocks (a `git status --porcelain` before reading the tree, a `git diff --stat | tail -n 20` summary, and similar). With `blueprint` on (the default), the hook allows a command whose every top-level fragment is an exact block in the shipped manifest, after normalization of unquoted trailing whitespace, comments and blank runs. Quoted bytes are preserved, and a carriage return, including in CRLF, makes the block ineligible. The whole-block digest is kept for audit, and only `kind: "command"` entries are looked up, so a compound is allowed only when each fragment is shipped. A block with a runtime value, a heredoc, an unterminated quote or a line continuation is skipped at build time and asks at run time. The hook also requires the shell context described above. A modified fragment, a partial compound or an always-ask class still asks. A configured `deny` stays binding. `blueprint: false` turns the allow off, and `blueprint-manifest.test.ts` keeps the manifest byte-derived from the published blocks.

Nothing in this plugin pushes, tags, or publishes. Release and publication remain human-owned.

### What the shell guard does not promise

The shell guard is a text classifier that decides whether a shell command line asks the user or runs. Catalogued tools use bounded safe forms; unlisted programs can stay quiet. Privilege wrappers require a positively admitted target form and reject its output options, output operands and file-creating wrappers. `su` always asks because its command is a shell string. It is a speed bump against accidental and obvious misuse by an agent, not a sandbox or a security boundary. A determined or tricked agent can still get code run through forms the classifier cannot see. For a hard boundary, use OS-level sandboxing or isolation around the agent, such as a container, VM, restricted user and network policy.

#### Limits kept by design

Evidence names below refer to files under `tests/unit/guardrails/` or to the named review check class.

- **Catalogued tool forms ask.** Listed package managers, project tools, runners and containers ask unless they match an exact safe form; unlisted programs can stay quiet without a privilege wrapper. `awk` and `tree` are not on the read-only list; every awk-family invocation asks, including apparently harmless programs. Why it stays: bounded tables avoid guessing an unfamiliar tool's operand language. In practice: a quiet unknown command is not proof of a harmless read. Evidence: `project-tools.test.ts`, `read-only-programs.test.ts`, `program-identity.test.ts`.
- **The safe forms are bounded and can run project code.** They cover `pytest` and `python -m pytest` with `-q`, `-x`, `-v`, `-s`, `-n VALUE`, `-k VALUE`, `-m VALUE`, `--tb VALUE`, `--maxfail VALUE`, `--co` or `--collect-only`, plus the literal disable pair `-p no:cacheprovider`; `ruff check`; `ruff format --check` or `--diff`; option-free `mypy`; exactly `tsc --noEmit`; exactly `npm test`, `npm run test|lint|format|typecheck|build|check`, and `npm --prefix <dir> run check`; exactly `make test|lint|format|typecheck`; `pre-commit run --files <literal paths>`; exactly `npm pack --dry-run`; and `node --check <script>`. The hook models `npm --prefix` and `node --check` for the parent session only; a role agent asks for them, as it does for a raw `ruff`, `mypy` or `uv run`. Path operands must be ordinary literal relative project paths; after a `cd` outside the project those literal relative operands stay admissible while absolute, home, glob and parent paths ask. The shipped rules grant the verification scripts without a prompt inside a role agent — the exact forms (`npm test`, `npm run test|lint|typecheck|check`, `make test|lint|typecheck`, `npm pack --dry-run`) plus the hook-bounded `pytest` family; formatter, build and `pre-commit` runs are not granted there and go through `rig_gate` in the parent. [`src/resources/permissions-guide.md`](src/resources/permissions-guide.md) lists them under "Workflow execution allows" and states the `guardrails: off` caveat. Why it stays: users need their chosen test, lint and build tooling. In practice: these commands can run the project's own code, and a test can do anything the agent's account can do; approve the project accordingly. Evidence: `project-tools.test.ts`, `workflow-commands.test.ts`, `program-identity.test.ts`.
- **Host verification requires a proven trusted directory or a permission answer.** This applies to the shipped `pytest`, `npm test` and `make test` shell allows as well as to positively modelled verification. The project checkout and own worktrees can satisfy the trust check. For third-party review worktrees, `code-review` assesses the code and asks for per-commit trust before host verification. Under `all-sandbox`, host verification is denied. See [Forked pull requests](#forked-pull-requests).
- **Root-changing and configuration options ask.** This includes `pytest -c ../pytest.ini` and options that move a tool's root or select another configuration; only the literal `-p no:cacheprovider` disable pair is modelled, and every other `-p` plugin load still asks. Why it stays: an input file can load code or redirect writes, so a filename is not proof of a harmless read. In practice: users approve tests and checks with custom configurations even when they trust the file. Evidence: `project-tools.test.ts`, `write-targets.test.ts`.
- **Shell syntax outside the small grammar asks.** Loops, same-text functions, arithmetic, most assignments and builtins, background jobs, complex parameter expansions and ambiguous comments are outside the quiet grammar. Why it stays: rejecting an unfamiliar construct avoids guessing how a shell will evaluate it. In practice: users approve ordinary shell scripts and even comments with unmatched quotes; a small literal assignment allowlist does not grant arbitrary environment changes. Evidence: `dynamic-code.test.ts`, `grammar-allowlist.test.ts`.
- **Writes need ordinary project paths.** Quiet write targets must be literal ASCII relative paths without a parent segment or a leading-dot segment outside `.github`, `.temp`, `.reports`, `.plans`, `.notes`, `.cache`, `.experiments` and `.developments`; moving to an unknown directory makes later writes ask. Why it stays: the guard cannot prove that an arbitrary path is an ordinary project file. In practice: users approve absolute, home, parent, non-ASCII and hidden-file writes, even legitimate ones, and cannot assume that an accepted relative path resolves without symlinks. Evidence: `write-targets.test.ts`.
- **Interpreter and debugger options need a positive match.** PHP, Julia and ts-node admit only `-h`, `-v`, `--help` and `--version`; Perl additionally admits `-V`, `-w` and `-X`, Ruby additionally admits `-w` and `-c`; Lua admits only `-v`; R/Rscript, IPython, tsx, Deno, Bun and gdb admit only `--help` and `--version`; lldb additionally admits `-v`, `-h`, `-x` and `--no-lldbinit`; osascript admits no options before its script. All other options ask, including abbreviations, attached values, module loads, load paths, initialization files and inline code. Python and Node retain their existing rules. Plain literal script-file runs retain their existing content-visibility limit; osascript words after its script are script arguments. Why it stays: understanding arbitrary programs would exceed a shell-text classifier's scope. In practice: even harmless programs and unsupported diagnostic flags need approval; an approved program can write files, run commands or use the network. Evidence: `positive-options.test.ts`, `launchers.test.ts`, `program-identity.test.ts`.
- **Saved prose can be treated as shell text.** A saved README, fenced command, Markdown bullet or other prose that reads as shell asks; a saved read-only Git script also asks, and unquoted attached parentheses have no file-extension exemption. Why it stays: the guard cannot reliably distinguish instructions from executable text by filename, and parentheses can execute shell code. In practice: saving documentation, Python or JavaScript examples, or a harmless Git inspection script may need approval. Evidence: `dynamic-code.test.ts`, `write-targets.test.ts`, `overasks.test.ts`.
- **Uncatalogued wrapper and launcher options ask when recognised as command channels.** Why it stays: guessing where an unfamiliar option ends and a program begins can hide execution. In practice: users approve unfamiliar launch syntax; unrecognised wrappers remain a separate open gap below. Evidence: `wrappers.test.ts`.
- **File-fed shells cannot be checked from their contents.** `bash < file` asks. A remote shell fed from a file is an accepted content-visibility limit: the current `ssh h < script.sh` is quiet, a regression from the previous commit's ask, retained because the classifier sees the path but not the script. Why it stays: the guard does not open script files or inspect the remote environment. In practice: local file-fed shell use needs approval, while the remote form can run unseen commands without a question; its remaining risk is also listed below. Evidence: `write-targets.test.ts`, static local and remote file-input checks.
- **Indirect options ask; literal reader filenames stay quiet.** Compiler and linker response files, configuration-as-options files and catalogued argument-file channels ask in separate, attached and equals spellings. This includes clang configuration, curl configuration, wget configuration, file-list inputs and patch in every form. Literal `@` filenames to cat, ls, head, tail, stat, sort, diff, cmp and wc, Git revisions, and search patterns stay quiet; option values still follow their own tables. Why it stays: some tools expand options where others read data. In practice: users approve indirect options and bulk input even when they trust the file. Evidence: `positive-options.test.ts`, `read-only-programs.test.ts`, `program-identity.test.ts`.
- **Listed installers and trust changes ask.** Listed system package managers and version managers ask, including apt, apt-get, dnf, yum, brew, port, nix and its hyphenated entry points, scoop, winget, choco, nodenv, goenv, proto, pkgx and easy_install. This also includes anacron, fcrontab, hook and schedule installers, `prek`, `direnv`, `mise` and its `rtx` alias, `asdf`, `nvm`, `fnm`, `pyenv`, `rbenv`, `volta`, `rustup`, `sdk` and `corepack` installation, activation or trust forms. Unlisted programs can stay quiet. Only `sudo` (including `sudo-rs`, `gsudo`, versioned names, absolute paths, executable suffixes and capitalization) and `doas` admit a target quietly, and only for a positively admitted read-only form through the wrapper chain. `run0`, system-level `systemd-run`, `machinectl`, `pkexec`, `su`, `gosu`, `pfexec`, `dzdo`, `pbrun`, `please`, `pleaseedit`, `doasedit`, `sudoedit`, `super`, `really`, `runas` and `ksu` always ask, regardless of target or option order. Unprivileged `systemd-run --user` retains its treatment only without machine, UID or GID selectors; it cannot remove inherited privilege. System-mode properties are never admitted. Output options such as `sort -o`, output operands such as `uniq input output`, and file-creating wrappers such as `flock` ask under privilege. `env` and `sudo` assignments use the same literal-name allowlist as command prefixes: names must be unquoted and unescaped, and values must be plain literals after quote removal. Safe assignments preserve read-only Git forms. Builtin `test` and `[` retain their operand checks under privilege, including absolute-path spellings. List-only forms of sudo, doas and their identity aliases print rights quietly, including `-n` and user selection; bare sudo, validation and invalidation ask. Why it stays: these commands can install code or arrange for it to run later outside the project. In practice: approving an untrusted installer can affect later shells, commits or scheduled jobs. Evidence: `wrappers.test.ts`, `program-identity.test.ts`, `project-tools.test.ts`.
- **Input-driven operands need an operand-safe form.** `xargs` accepts appended or replacement input quietly only for a short table of direct programs without write or execution options, such as cat, ls and wc, or a recognised reader whose parsed `--` ends options before input words. Targets behind wrappers ask, including `xargs sudo cat`, `xargs env cat` and `xargs nohup cat`; `sudo xargs cat` remains a read form. An external printf with a literal format not starting with `-`, including after `--`, also stays quiet; direct builtin printf retains its arithmetic checks. The program word cannot contain the replacement string. Other targets ask regardless of pipe, heredoc or argument-file input. BSD `time -l`, `-h`, `-p` and their clusters preserve the target's verdict. Why it stays: input words can become options as well as filenames. In practice: bulk rg, file, less and diff invocations need approval unless options are bounded. Evidence: `program-identity.test.ts`, `wrappers.test.ts`.
- **Read-only entries do not inherit write options.** Every `sed` in-place spelling asks, including GNU and BSD suffix and cluster forms; other programs' write or execution modes must leave the read-only path and be checked separately or ask. Why it stays: a familiar program name does not make all its modes read-only. In practice: users approve in-place edits and uncatalogued options, including some routine read options; a quiet read entry is not permission to overwrite its operands. Evidence: `positive-options.test.ts`, `read-only-programs.test.ts`, `overasks.test.ts`.

#### Known gaps

The following content and environment limits remain open. Regression tests and static classification cover program identity, argument-file options, installers and the bounded safe forms; they do not prove runtime isolation.

- **Open — code stored in files or transformed before execution.** Earlier reviews recorded heredocs written to a file and then run by path, printf/echo-written scripts, transformed bodies and other-language scripts calling commands. A current direct heredoc containing `git push` followed by `bash run.sh` asks, but `bash run.sh` and `python3 script.py` alone are quiet. In practice: an agent can run unseen file contents, including destructive or publishing code, without a question. Evidence: `persisted-bodies.test.ts`, persisted-script and transformed-body review checks; current static file-launch checks.
- **Open — shell options before a script.** Current static checks leave `bash +x script.sh` and `bash +o errexit script.sh` quiet; the recorded `bash --rcfile /dev/null script.sh` form now asks. In practice: an agent can still run an unchecked script through the quiet option forms, with the account's file and network access. Evidence: `launchers.test.ts`, `write-targets.test.ts`, shell-option-before-script review checks.
- **Open — function, alias and execution indirection coverage.** Same-text shell functions and aliases, redefinition order and `exec -a` were recorded as classifier limits; current samples defining a function or alias that pushes, and `exec -a label git push`, all ask. Those samples do not establish complete coverage of shell name resolution. In practice: an unrecognised indirection could let a tricked agent execute a different program from the one the text appears to name. Evidence: `wrappers.test.ts`, `dynamic-code.test.ts`, function and alias review checks.
- **Open — inherited state and indirect write destinations.** The guard does not track environment variables or files supplied outside the command text, earlier-call symlinks, archives unpacked into configuration directories, `core.hooksPath` pointing at an ordinary directory, or commands inside a named configuration such as `ssh -F`. In practice: an agent's apparently ordinary command can load other code or reach files outside the project; users can lose data or have code run later through hooks or configuration. Evidence: `guardrails.ts` lexical write-target and command-option limits; inherited-state and indirect-write review checks.
- **Open — other platforms and shell languages.** Windows spellings and fish/csh/pwsh bodies had partial or no semantic coverage in the final review. Normalising executable suffixes does not prove those shells' syntax is understood. In practice: users on those platforms may encounter extra prompts or an unseen execution path that runs code without asking. Evidence: platform and alternate-shell review coverage checks, `program-identity.test.ts`.
- **Open — unrecognised wrappers and launchers.** Recognised opaque shell bodies ask, but a current `mystery-wrapper payload` sample is quiet because the classifier does not know that program's operand language. In practice: an agent can invoke a launcher that interprets an innocent-looking operand as code, potentially writing, deleting or publishing without a question. Evidence: `wrappers.test.ts`, `guardrails.ts` unlisted-wrapper limit, static unknown-wrapper check.
- **Open — code and file input behind a safe-looking form.** A safe-list command can honour inherited environment and project configuration, and the remote file-fed shell above still runs unseen input. Allowing the project's chosen code is deliberate; verifying what that code actually does remains outside this classifier. In practice: a malicious test or build, or a remote script, can use the agent's privileges without an additional guard prompt. Evidence: `project-tools.test.ts`, `write-targets.test.ts`, project-code and remote-file-input review checks. The regression suite also checks quiet numbered and executable-suffixed pytest entry points, Python module and tool-script launches, time-wrapped reads, and literal reader filenames. Script contents and platform shell semantics remain subject to the limits above.

## CLI

| Command                                          | Effect                                                                                                                              |
| ------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------- |
| `opencode-rig setup`                             | Install the role agents, merge the shipped rules, and write the global instructions block.                                          |
| `opencode-rig setup --adopt-claude-instructions` | Also copy `~/.claude/CLAUDE.md` into the global instructions file.                                                                  |
| `opencode-rig setup --agents-only`               | Install or verify only the role agents; skip the rule merge and the instructions block.                                             |
| `opencode-rig init`                              | Alias for `setup`. Install or refresh the role agents and merge the shipped permission rules. Stops on an edited or unstamped file. |
| `opencode-rig check`                             | Verify installed agents against this package and report the permission rules, without writing.                                      |
| `opencode-rig init --upgrade`                    | Replace stale or locally edited stamped agents.                                                                                     |
| `opencode-rig remove`                            | Remove unedited files that carry the opencode-rig stamp, plus the global block setup wrote.                                         |
| `opencode-rig doctor`                            | Report install and environment health.                                                                                              |
| `opencode-rig doctor --assets`                   | Also curate shipped skill and role cards for roster drift and dead links.                                                           |
| `opencode-rig print-config`                      | Print the shipped permission rules for a hand-edited configuration.                                                                 |
| `opencode-rig version`                           | Print the package version.                                                                                                          |

Use `--project` to target `.opencode/agents` and the project's `opencode.jsonc` or `opencode.json` at the Git root instead of the global configuration directory. Outside Git, it uses the current directory. It redirects the rule merge as well as the agents.

The CLI doctor checks installation and environment basics. With `--assets`, it also checks the shipped file rosters, card structure, links, duplicate prose, and size. Use the in-session `rig_doctor` tool for plugin load, version-source agreement, Git grant, configured gates, stale runs, and exact frontmatter-description agreement with the routing manifest; a healthy CLI result does not establish those checks passed.

## Upgrading and removal

```bash
opencode plugin update 'github:Borda/AI-Rig#main::path:plugins/opencode-rig'
opencode-rig init --upgrade
```

Removal is the reverse:

```bash
opencode-rig remove
opencode plugin remove opencode-rig
```

`remove` keeps any agent file you wrote yourself, and any stamped agent file you edited after install; only unedited stamped files are deleted. A copied card, or one `remove` cannot verify, is kept and reported. It does not undo the permission rules `init` merged into your configuration: those survive the removal and have to be removed by hand from `opencode.json` or `opencode.jsonc`. Re-running `init --upgrade` restores the agent files after a package upgrade. `init` replaces the configuration file with a complete new copy that adds the shipped rules ahead of yours and leaves your existing text and comments as they were. Creating a new file needs a filesystem with hard links, and `init` fails with the link error where there are none. It keeps no backup of the previous content, so to roll the rules back delete the shipped entries from your configuration by hand — and keep your own copy before the first merge, because a file you already keep under version control already has one.

## Design boundaries

- No DAG or wave scheduler, approval allowlist parser, native question provider, or agent-shim lifecycle. Workflows are bounded by skill contracts instead.
- The permission rules are merged at install time only. `init` writes them once and every role agent carries the shared allowlist in its frontmatter; `src/guardrails.ts` never reads the ruleset, so no session-time rule evaluation happens.
- No remote mutation, ever. `rig-release` assesses readiness and stops there.
- No invented checks. If no gate is configured, a run needs an explicit exemption and the manual check that replaces it.
- Prompt rules are not a sandbox. The permission hook is host-enforced; workflow discipline is skill-enforced.
- A reviewer's report proves review happened, not that no defect exists. Unreviewed areas stay coverage gaps.
- A run certifies the paths it binds. An edit outside the recorded scope is invisible to that run's evidence, so the handoff maps every changed path to an in-scope row instead of completing around the gap. The trivial-path size report is accounting, not a security boundary: it proves what the run measured, not that the working tree contains nothing else.
- The plugin does not defend against an agent that runs arbitrary shell or scripts and then declines to record what it did. The shell guard is a speed bump, the permission hook is host-enforced, and the evidence model certifies end states and recorded paths. Findings of that class are documented limits, not contract defects; the review protocol in the convergence reference says how they are triaged.
- The trivial-path check inspects the owned path at start, refresh, record and gate time. It is a snapshot: a symlink or directory created and removed between two calls cannot be observed, and the shell/script boundary is the real write gate. A file above 4 MiB is not measured for lines and is reported as a limit.

## Development

```bash
npm install
npm run check
```

`npm run check` runs the typecheck, the Vitest suite, the version-source check, and the tarball content check. Focused runs:

```bash
npx vitest run tests/unit/guardrails/guardrails.test.ts
node scripts/sync_version.mjs --check
node scripts/pack_check.mjs
```

## Documentation

- [Evidence rules](src/resources/references/evidence.md)
- [Commit handoff](src/resources/references/commit-handoff.md)
- [Commit attribution](src/resources/references/commit-rules.md)
- [Worktree placement](src/resources/references/worktree-rules.md)
- [Convergence](src/resources/references/convergence.md)
- [Permission reference](src/resources/permissions-guide.md)
- [Changelog](CHANGELOG.md)

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
