# OSS — /oss:resolve

[📖 OSS README](../README.md)

Reference for `/oss:resolve`, the step that turns review feedback into committed fixes on a pull request. It works through checkpoints, tests and a guarded push, so you stay in charge of what lands.

| At a glance |  |
| -- | -- |
| Use when | Review findings or PR comments must become committed fixes |
| Invocation | `/oss:resolve 55`, `/oss:resolve report`, `/oss:resolve 55 report` or `/oss:resolve` |
| Produces | `.reports/resolve/<timestamp>/` |
| Related | [/oss:review](review.md) · [setup and configuration](configuration.md) |

## Skills reference

______________________________________________________________________

<a id="oss-resolve"></a>

### /oss:resolve

Applies review findings to the codebase. It reads live PR comments, a saved review report, or both, then deduplicates them, resolves conflicts and implements the fixes.

**Preflight and checkout**

- Preflight fetches `origin` without pulling or merging the caller's branch.
- Checkout verifies both the expected branch and exact PR-head OID.
- Fork heads named like the upstream default use a local `pr-<N>-<head>` alias, with an explicit remote-head refspec handed to the user for manual push.
- Closed/non-editable PRs stop before checkout.
- Stage mode and detached recovery preserve pending work.

**Repository hooks** follow the local Git setup:

| Situation | What happens |
| -- | -- |
| No installed hook, or installed hooks whose in-tree inputs (hook scripts, `.husky`, `.githooks`, `.pre-commit-config.*`, `package.json`) the PR leaves identical to its base | Nothing is asked |
| The PR changes a hook input, or the base cannot be compared | The parent shows the exact commands/configuration and records per-run approval |

- The answer can be remembered per repository: an approval bound to those exact hook bytes, or a never-run policy, stored in the Git common directory.
- Approved formatter failures retry once only within selected worktree and index paths.

**Execution architecture** — animated diagram of fans, joins and gates.

![/oss:resolve execution architecture: fans, joins and gates (animated)](../assets/images/resolve-arch.svg)

**Purpose:** Close the gap between "reviewer said X" and "X in code." One command: open findings → committed fixes. The final report prints a bare `Link:` to the PR under its heading.

**Reject-gate interlock:** if the newest `/oss:review` report for this PR carries `Gate: REJECT_<GROUND>` (any of the 8 grounds above), resolve refuses to start unless the PR's head commit has changed since that review — a rejected premise isn't something a code fix resolves. `Gate: BLOCK` (e.g. red CI) and everything else proceed normally.

**Invocation:**

```text
/oss:resolve 55                # pr mode — apply fixes from live GitHub PR comments
/oss:resolve report            # report mode — apply fixes from the saved /oss:review report
/oss:resolve 55 report         # pr + report mode — both sources, deduplicated (`report 55` works too)
/oss:resolve                   # review-handoff mode — picks up from the last /oss:review run
```

**Source modes:**

| Arguments | Mode | Source | When to use |
| -- | -- | -- | -- |
| `55` (PR number) | pr | Live GitHub PR comments | Apply feedback posted directly on GitHub |
| `report` | report | Saved `/oss:review` findings file | Apply findings from last review run |
| `55 report` | pr + report | Both, aggregated | Full close — deduplicates across both inputs |
| _(none)_ | review-handoff | Review-handoff | Continues directly from last `/oss:review` run this session |

**Report handling**

- **Report source is PR-scoped.**
  - The newest report *for this PR* is located once and reused, so two PRs under review can never mix findings.
  - When no readable report exists, resolve asks before producing one — continue without report findings, stop with the `/oss:review <PR#>` command printed, or abort.
  - It never silently falls back to GitHub comments only and never starts a review fan-out itself.
- **Discovery** looks in `.reports/review/pr-*/run-*/review-report.md` (and the legacy `.reports/review/*/review-report.md`).
  - A Codex-native report (`.reports/codex/review/*/review-notes.md`) is detected and refused with an explicit message so a blocking finding never goes unactioned; pass the PR number explicitly instead.
- **Verdicts:** report `Outcome:` is `APPROVE`, `MINOR_EDITS`, `MAJOR_REVISION`, `INSUFFICIENT_BUT_PROMISING`, `REJECT` or literal `null` (archived reports with `NEEDS_WORK` or `REQUEST_CHANGES` are still read), optionally preceded by its verdict symbol.
  - Intake tolerates case and word-separator variations; missing verdicts, placeholders and glued suffixes keep the report incomplete.
- **Findings are reused, not re-derived.**
  - With `findings.jsonl` beside the report, resolve loads it directly; older reports are parsed once into the same shape.
  - Merging never renumbers: GitHub items keep ids `1..G`, unmatched review findings are appended from `G+1`.
  - A terse GitHub comment at the same `file:line` as a review finding (or judged the same target) inherits that finding's full text and evidence.
  - A short comment no finding covers is reassessed from scratch.
- **Intake gate:** a report that fails intake is never repaired in place. Resolve prints a graded gap table and asks what to do:
  - proceed with the valid parts (only when no gap is critical)
  - rerun review for selected gaps (`/oss:review <N> --fill-gaps <report> --roles … --candidates …`)
  - rerun in full
  - abort
- Evidenced later fixes complete their selected tasks without a new commit; unverified items remain pending obligations.

**Execution approvals are decided early and asked up front, last.**

- For a PR, the sandbox question for fork-PR code and the repository-hook question (when the PR changes hook inputs) are decided right after checkout.
- They are asked at the selection gate, after scope, commit mode, grouping, dispatch and push, so the rest of the run needs no one at the keyboard.
- `report` mode with a PR number asks them at the Step 8 prelude instead, because its selection gate comes before the checkout.
- One case asks again mid-run: when the base merge or later work touches a dependency manifest the guard refuses the first test as stale, and the PR-code question is asked once more at the then-current commit.
- a second refusal at the same commit is reported as tests not run.
- Before every merge commit resolve refreshes the hook approval it made itself.
- A hook approval you gave that no longer matches the merged files is dropped, the merge commits with hooks disabled and the report names it under Repository hooks.
- When the last gate call has no free slot they share one extra call right after it.
- Every answer, "Do not run" included, is recorded so a later pass never overrides it.

**A clean scan skips the question; resolve's runs stay in the sandbox.**

- Up to the final step (next section), resolve binds the sandbox without asking when all three hold:
  - `code-safety.json` beside the report records the same head with risk `none`
  - this run's own scan of that head also finds nothing
  - the host has a usable sandbox
- Resolve merges the base and edits files before it tests, so what runs is not the scanned head, and only `/oss:review`, which runs the scanned head itself, runs a clean scan without the sandbox.
- The final report's `PR code:` line says so, with the head.
- The scan is a static heuristic, so any finding, a moved head, a missing record or a host without a sandbox asks, with the sandbox as the first answer.
- When the base merge makes an earlier sandbox approval stale, a clean rescan of the merged commit renews it without asking again; an earlier unsandboxed answer, any finding or a host without a sandbox asks as before.

**The final lint and QA step runs without the sandbox and without asking.**

- The selected findings are resolved by then, so lint, QA and the full suite of a fork PR run in the guard's disposable copy with a cleared environment but no sandbox, whatever the scan found.
- A **Do not run PR code** answer still stops it.
- Started with `--sandbox`, resolve asks at that step whether to still use the sandbox.

> [!WARNING]
>
> That code can reach the network, `~/.ssh`, the keychain and the `gh` token.

**Run record.** Resolve keeps one durable state record per run, `<run-dir>/run-record.json` (scope, spawned and returned roles, decisions, publication, commit receipt), written at every state change.

- Run-record commands use the normal Bash permission flow.
- A resumed run restarts from it after a compaction, spawn failure or restart rather than from report text, branch names or conversation.
- If the record is missing, unreadable, of an unsupported version, for another skill or for a different PR head, the run stops and names the reason (`run-record-missing`, `-unreadable`, `-version-unsupported`, `-wrong-skill`, `-stale-head`).

**How it works.** A run has three phases, so you can see what happens between your command and the push:

1. **Intelligence gathering**
   - `bin/fetch_pr_intel.py` fetches the full PR thread (conversation comments, reviews, inline comments with resolved-thread flags, commits, linked issues) into one deduplicated file without a model.
   - A Haiku subagent then classifies each finding; the orchestrator reads a compact classified table.
2. **Conflict resolution**
   - Merge conflicts are resolved semantically (read intent from both sides; never mechanical "take ours"/"take theirs").
   - Checkout and the trial merge start in the same turn as the intelligence subagent; conflict resolution is dispatched right after you answer, beside the first challenge wave.
   - While files conflict, challengers read from the pinned PR head.
   - Over 20 conflicted files → abort and report.
3. **Action item implementation** — three-phase parallel dispatch:
   - **Challenge** (read-only, grouped by domain, all groups concurrent):
     - Each challenger reads the reviewer's evidence file before the code.
     - A finding the review's independent verifier already confirmed is not re-proven unless the PR head moved since the review.
     - Challengers take at most 12 items each.
   - **Implementation** (grouped by specialist: `sw-engineer`, `qa-specialist`, `doc-scribe`, `linting-expert`, `perf-optimizer`, `solution-architect`): each group runs in its own isolated `git worktree` pinned to the PR head, at most 5 items per agent (8 with per-specialist dispatch).
     - `sw-engineer` groups whose highest effort is high or medium (no extra-high-effort item) run on the sonnet model; medium-only groups are included deliberately, since that work is smaller, never harder. Those groups also pass their own effort level at spawn, because the agent's default is extra-high; an extra-high group passes none.
     - A single file with more items than the cap runs as a chain of agents, each building on the previous one's commits.
     - Two grouping tiebreaks cut merge conflicts: a file-ownership tiebreak gives every contested file to one specialist, and a soft import-coupling merge keeps a rename and its callers in one worktree.
   - **Merge-back**: the orchestrator cherry-picks every item's commit onto the PR branch sequentially, most-central group first. Conflicts that slip through use the same semantic resolution as step 2. A branch mutex blocks a second concurrent resolve run, and a HEAD fingerprint flags any external write that lands mid-flight.
   - Items of medium/high effort touching a single file with a code, test, docs, style, config, or CI change may instead route through `bridge:implement` one at a time from a clean worktree; `--agent <name>` overrides routing.
     - When the bridge reports that Codex is out of credits or over its usage limit (a quota stop recorded in the bridge's incident file, not just the reply wording), no further item goes to Codex in that run.
     - That item and every later one run through the specialists instead, and the final report says Codex was blocked by quota.
     - A challenger that reports its own Codex cross-check stopped on quota has the same effect: no further item goes to Codex, and later challengers skip their cross-check.
     - A bare review comment passed to `/oss:resolve` follows the same rule: the comment goes to the matching specialist and the Codex review loop stops.
     - Rate limits and model-capacity stops keep the earlier handling.
     - A commit carries the Codex co-author trailer only when it includes an item Codex implemented; items the specialists finished, including those after a quota stop, never add it.
   - Per-item verdicts and `[resolve No.N]` attribution remain.
   - Every selected item runs in one pass, so a large selection never needs a rerun.
   - After a review report is consumed, each finding's outcome (`fixed`, `self-resolved`, `rejected`, `skipped`, `pending`) is appended to `resolution.jsonl` beside it.
   - A later `/oss:review` of the PR re-checks earlier fixes and rejected findings.
   - After the report, resolve offers a checklist when review threads of the PR are still open, even if nothing changed. You resolve threads with a published fix directly. For a rejected suggestion it drafts a short reply with the reason, which you post before resolving. Threads whose fix is not published yet stay open. Resolve never posts or resolves anything itself.

**Item selection.** Between gathering and implementation, resolve lists every pending item as a plain `#<id> [<type>] <summary>` line in the bulk question's text, most severe first, within a 1,500-character budget.

- Past the budget it lists the top items, pending counts by type and the path of the run's `action-items-table.md`; closed items are named by count.
- The full table is written before the call and printed once as the last text of the message that issues the picker.
- Every selection call opens with the bulk-action page: `+All [req]`, `+All [suggest]`, `ALL (req + suggest)`, `Skip all`. To pick items yourself, tick them on the item pages; a bulk choice adds to your ticks and never discards them (`Skip all` applies only when you tick nothing).
- Items are split into checkbox questions of two or three items each.
  - Past 18 items per-item checkboxes are replaced by the saved table plus the bulk, commit, grouping and dispatch questions.
  - Resolved/addressed IDs can be typed explicitly in the bulk menu.
- Commit mode and (for "By topic group") the grouping strategy ride in the same call.
  - Grouping is by change domain, by file, by specialist, or your own `<id>=<topic>` labels.
  - Topic-group commits get Conventional Commits subjects.
- Report mode uses the same selection and commit-mode gate before checkout or implementation.

**Dispatch granularity** (asked at the same gate):

| Choice | Effect |
| -- | -- |
| `Auto` (default) | Pool-capped waves, at most 5 items per agent |
| `Sequential` | One worktree at a time |
| `Per specialist` | Up to 8 items per agent, so most specialists get a single worktree (a specialist with more than 8 is still split) |
| `Custom` | Asks again at the Phase 1 → Phase 2 boundary, showing the formed groups |

The answer changes wave width and sub-group size only — specialist routing and the grouping tiebreaks are unaffected.

**Tests run where they pay off.**

- QA compares every public function that this run's fixes or its merge of the target branch affected with the contributor's version and the target branch, also when the merge had no conflict. An input that worked in either and no longer does stops the push, even when all tests pass, but only when QA shows the edit of this run at which it stopped working and no review item asked for the change; that fix is narrowed or reverted, or the merge corrected. Every other lost input is a warning in the report: one that the contributor or the target had already lost before the merge, one that was in your uncommitted edits when the run started, and one whose cause could not be shown. Limits of this comparison:
  - After a merge, an input that worked right before it in this run is compared too, not only one that worked in the two versions.
  - On a checkout with uncommitted changes, the run cannot see that it changed a file that was already new, or took back one of your edits.
  - A private helper that a fix changed is not followed to public functions the run did not touch.
- Implementation and QA agents run only tests covering their changed files (codemap test-impact when available, name/import heuristics otherwise).
- The repository's full-suite command runs in the background at the end of the lint/QA gate — once when it passes, again after each fix (within the gate's 3-iteration cap) — so a green full suite is the last test evidence before push.
- It is skipped when every item was lint/typo class, and when the run edited only user documentation (`.md`/`.rst`, not skills, agents, rules or prompts).
  - QA is skipped too and the report notes `full test suite not run — documentation-only change` as a zero-weight confidence gap.
  - `/oss:review` notes the same gap on Docs-only PRs.
- Every resolve cycle closes with parallel `foundry:linting-expert` + `foundry:qa-specialist` passes before the final report.

**Fewer turns while it runs.** Progress tasks ride along with real work, git state is read with one `git_state_snapshot.py` call, and background agents are never polled: each spawn gets a deadline, and an agent that stops without its deliverable is reported as timed out immediately.

**Almost everything is asked up front.** The gate also asks whether you intend to push after lint/QA passes and whether to open the PR in the browser afterwards. After you answer, conflict commit, implementation and lint/QA proceed without another question, so you can walk away.

- Before pushing, resolve asks you to confirm with the diff stat and commit count in front of you — unless you chose "don't push".
- The target branch is merged early and re-checked before lint/QA and before the push confirmation; if it advanced, resolve re-merges it (up to 2 times) and offers a re-sync before pushing.
- Separate push approval binds the checkout HEAD, branch and configured remote to one push. Decline cancels only that pending question in the current session, and resolve retires pending run-push approvals after recording delivery.
- A push you did not authorize never happens.
  - A rejected (non-fast-forward) or blocked push is not retried or forced.
  - With no upstream tracking, resolve hands you the exact command instead.
- The final reply shows the PR number and canonical link beside delivery.
  - A successful push is verified against the PR head.
  - For skipped, blocked or rejected pushes, the report checks remote history, uses recorded pull intervals to exclude incoming commits, and marks incomplete history inconclusive.
  - A rejected remote push includes Git's error and the resulting confidence gap.
  - A skipped push records your decision.
- From the lint and QA gate onward, each run keeps an incomplete `resolve-report.md` until the final report replaces it.
  - The final report gives the reasons recovery work was kept and only offers force deletion after branch ancestry or landed tree content is proven.
  - Unproven branches get inspection guidance.
  - Worktrees get removal commands only when their tips have an independent surviving ref.
  - Items requiring a GitHub write come with commands for your approval.
- Resolve switches back to your starting branch only after a successful push; otherwise it stays on the PR branch holding the commits.

**Reuse after `/oss:review`.** The blast-radius check reuses per-module codemap answers review already computed. Reuse is fail-closed: the answer must match the current index commit, scan time and file stamp; otherwise (or with no review artifact or no codemap plugin) the module is queried live — no behaviour change.

**Severity → triage type mapping** (report mode):

| Review severity | Section | Resolve `type` |
| -- | -- | -- |
| any severity | `### [blocking] Critical` | `[req]` |
| CRITICAL | any | `[req]` |
| HIGH | any | `[req]` |
| MEDIUM | Architecture, Performance, API Design (code-related) | `[req]` |
| MEDIUM | Test Coverage, Documentation, Static Analysis, Codex Co-Review | `[suggest]` |
| LOW | all other sections | `[suggest]` — one row per finding the report prints, never dropped |

`[req]` items apply by default on bulk-action; `[suggest]` items need explicit selection.

- Security findings inherit severity from `/oss:review` (hardcoded secrets → CRITICAL, dep CVEs → HIGH) — there is no separate security category.
- LOW findings are never clustered; root-cause-merged rows fold into the survivor's item.

**Guard rails:**

- Any number of selected items dispatches in one pass — no cap question, no rerun for a remainder.
  - Challengers take at most 12 items each, all in parallel waves.
  - Implementation agents take at most 5 items each (8 with per-specialist dispatch) in pool-capped waves; sequential dispatch runs one worktree at a time, and a single file with more items than the cap runs as a serial chain of agents.
  - With more than 50 pending items, the bulk-action question's text warns that selecting more than 50 means one long run, so you see it while choosing; when more than 50 were selected, the final report repeats it in one line.
  - No dispatch silently drops a selected item
- More than 20 conflicted files → aborts, reports; you review manually
- Git push requires explicit confirmation before executing
- Core invariant: uses `git merge`, never `git rebase` — preserves history

**Flags:**

| Flag | Effect |
| -- | -- |
| `--worktree` | Opt-in. Wrap the whole run in an isolated git worktree (base: HEAD) entered before `gh pr checkout`, so the checkout, per-specialist worktrees, and cherry-picks never touch your main tree/branch. Commits push to the fork only after explicit confirmation |
| `--no-challenge` | Skip per-item challenge validation |
| `--sandbox` | Enforce the sandbox for every run of fork-PR code. More below. |
| `--agent <name>` | Select the implementation/intelligence agent instead of the default Codex path |
| `--codemap` / `--no-codemap` | Require or disable codemap structural context; default is automatic when available |
| `--keep "<items>"` | Append quoted string to compaction contract's `preserve:` line — items survive auto-compact mid-run (advanced; long multi-agent sessions) |

`--sandbox` in detail:

- No **Run without sandbox** option.
- No question while the scan's risk level is `none` or `borderline`.
- A host without a sandbox reports the tests as not run.
- The final lint and QA step asks whether to still use the sandbox.

**Output location:** `.reports/resolve/<timestamp>/`

See also: [OSS — /oss:analyse](analyse.md) · [OSS — /oss:review](review.md) · [OSS — /oss:release](release.md) · [OSS — agents reference](agents.md) · [OSS — setup and configuration](configuration.md) · [OSS — troubleshooting](troubleshooting.md)
