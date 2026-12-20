# AI-Rig — practical workflow sequences

[← AI-Rig README](../../README.md)

Task-shaped sequences across the packages: which skills to run, in which order, and what each hands to the next. Each step leaves evidence the next one can check, which is why the order matters. Try the one closest to a job you have, and adjust it to your project.

Read each sequence the same way. The **Needs** line names the plugins to install. Identifiers such as `42`, `123`, `mypackage.auth` and `program.md` are examples: substitute your own issue or PR number, dotted module name and contract file. The **Stop** line says when to pause for a human decision instead of running the next command.

## 🗺️ Practical workflow sequences

### Bug report to verified fix

Needs: `oss` (with an authenticated `gh`) and `develop`. Both are Claude Code plugins.

```text
/oss:analyse 42
/develop:fix 42
/develop:review
```

- `/oss:analyse 42` summarizes GitHub issue 42 in a report under `.reports/analyse/` and prints a `Next:` list of suggested commands. Inspect the summary against the issue before acting on it.
- `/develop:fix 42` fetches the issue and its comments, reproduces the bug with a failing test, then fixes it. Inspect the failing test: only a test that fails on the unfixed code counts as a reproduction.
- `/develop:review` reviews the local change and writes `.reports/develop-review/<timestamp>/review-report.md`.
- Stop when the reproduction step cannot make a test fail, or when the review reports findings you cannot accept.

#### Diagnosis first, when the cause is unknown

Needs: `develop`.

When the symptom is clear but the cause is not, investigate before fixing:

```text
/develop:debug "intermittent timeout on /api/predict under load"
/develop:fix "intermittent timeout on /api/predict under load" --diagnosis .plans/active/debug_intermittent-timeout-api-predict.md
```

- `/develop:debug` gathers signals, forms one confirmed root-cause hypothesis and writes a diagnosis file to `.plans/active/debug_<slug>.md`, then prints the exact `/develop:fix --diagnosis <path>` command to run.
- `/develop:fix ... --diagnosis <path>` skips only the root-cause analysis; it still verifies the regression gate. Read the diagnosis file before running fix, since fix trusts its root cause.

In Codex:

```text
$codex-rig:investigate diagnose the reported failure
$codex-rig:implement apply the verified fix
$codex-rig:code-review review the resulting diff
```

In OpenCode:

```text
/rig-investigate diagnose the reported failure
/rig-implement apply the verified fix
/code-review review the resulting diff
```

### ML idea to reviewable result

Needs: `research`, plus `jq`, Git and a clean worktree before the run.

```text
/research:topic "candidate method"
/research:plan "state the measurable goal"
/research:judge program.md
/research:run program.md
/research:retro
```

- `/research:topic` writes a literature report and a codebase-mapped recommendation under `.reports/research/`.
- `/research:plan` writes the `program.md` contract. Check that its metric and guard are shell commands you can run yourself ([the experiment contract](../../plugins/cc_research/docs/experiment-contract.md)).
- `/research:judge` ends in `APPROVED`, `NEEDS-REVISION` or `BLOCKED` in `.reports/research/judge-<branch>-<date>.md`.
- `/research:run` keeps or reverts one scoped change per iteration and records state and reports under `.experiments/` and `.reports/research/`.
- `/research:retro` writes `.reports/research/retro-<branch>-<date>.md`.
- Stop and revise the contract when the judge says `NEEDS-REVISION` or `BLOCKED`; never start a run on it.

### Structural question to safer refactor

Needs: `codemap-py` (also usable from Codex) and `develop`.

```text
/codemap-py:scan-codebase
/codemap-py:query-code rdeps mypackage.auth
/develop:refactor "change the authenticated request boundary"
```

- `/codemap-py:scan-codebase` builds the local static index; the query result carries a freshness and coverage block.
- `/codemap-py:query-code rdeps mypackage.auth` lists who imports `mypackage.auth`. Read the importers it names; dynamic imports and callbacks stay invisible.
- `/develop:refactor` locks current behavior with tests before changing structure.
- Stop when the index reports stale or absent: rescan before trusting the list.

### PR review to selected remediation

Needs: `oss` with an authenticated `gh`. For the Codex form, `codex-rig`.

```text
/oss:review 123
/oss:resolve 123 report
```

- `/oss:review 123` reviews PR 123 in parallel and writes `.reports/review/pr-123/run-<NNN>/review-report.md`. Read the ranked findings.
- `/oss:resolve 123 report` works from that saved report instead of reviewing again. Replies it drafts stay with you to review and post.
- Stop after the review if you disagree with the findings, and run resolve only for the PR and report you accept.

In Codex:

```text
$codex-rig:code-review #123
$codex-rig:code-remediate #123 +review
```

Remediation that committed in a worktree ends by showing the exact commit and asking you to **Approve** or **Deny** a push. Nothing is published before that answer.

### Fuzzy idea to scoped implementation

Needs: `foundry` and `develop`.

<details>
<summary><strong>Show the clarify → plan → implement path</strong></summary>

```text
/foundry:brainstorm "add caching to the data pipeline"
/develop:plan "turn the approved outline into a measurable change"
/develop:feature "implement the accepted contract"
/develop:review
```

- `/foundry:brainstorm` produces a tree, then a spec, then an action plan under `.plans/blueprint/`.
- `/develop:plan` writes `.plans/active/plan-<slug>-<ts>.md` with classification, affected files and risks, and no code.
- `/develop:feature` implements against that plan, starting from a failing demo.

Keep the approved outline, acceptance statement, demo or reproduction evidence, and review result together. If the task is still ambiguous, stop at planning rather than presenting a speculative implementation as complete.

</details>

See also: [AI-Rig — what each package solves](packages.md) · [AI-Rig — how the packages compose](architecture.md) · [AI-Rig — artifacts, evidence and current boundaries](artifacts.md) · [AI-Rig — checkout, upgrade, removal and troubleshooting](maintenance.md)
