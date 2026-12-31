# Release findings and fixes

Read in `audit` and `prepare` before the head is pinned. The release parent owns every question, fix run, landing and record entry here; a spawned child never does. Fixes run through [Code Remediate](../code-remediate/SKILL.md). This skill edits no product source itself: its only source change is landing verified fixes on the release branch, and only `prepare` does that.

Resolving is one pass: fix the selected findings once, verify, land, report. It is not a request to repeat review and fixes until reviewers are clean. **One round per release** in step 04 of the skill says what happens to a finding that comes later.

## Script

Run every command from the release checkout and give files as absolute paths:

```text
PLUGIN_ROOT/bin/python PLUGIN_ROOT/shared/release_fix_plan.py <command> --branch '<release branch>' [values and options]
```

| Command | Use |
| -- | -- |
| `begin 'mode=<audit or prepare>' 'version=<version>' 'run_dir=<run directory>' 'baseline_file=<run directory>/published-baseline.txt'` | Begin the run (`RECORD=`), before anything is landed or pinned. The user gave no version → `version=next`. First write the full commit ID of the published release this one is compared with to that file: the release tag of `release-evidence.md`, also when it is off-branch and the range starts at a common ancestor. Earlier reviews and answers count only for that release. A first release has none: leave the value out |
| `show [--offline]` | Everything recorded, how far the run came (`RUN=phase`), one `NEXT=` step per fix and one `GATE=` line |
| `pin 'range=<base>..<head>' 'next_step=<step after the pin>' --end <head> [--open-findings '<file>']` | Record the head this run audits (`AUDITED_END=`), and say what the run brought onto the branch until now, which resolved findings have to be judged again and whether the list was written elsewhere. A named list that is missing is refused |
| `save --findings '<file>'` | Add findings or change the named ones; prints every `ID=`, and `LATE=` for one it deferred because the fix round of the release is over. A new row that repeats a recorded issue and location is refused with the ID to use |
| `reviewed` | Every planned reviewer finished on the pinned range and the findings are saved; the next run reviews only later commits. Not for a first release, which has no baseline commit |
| `note '<key>=<value>' ...` | Add to the run header, which `show` repeats as `RUN=` lines |
| `table [--public] [--out '<file>']` | Render the findings: with sources and evidence for private reports, with `--public` for the repository |
| `checkout [--end <head>]` | Whether the release checkout can take a landing now |
| `targets --end <head>` | `REPO=`, `REMOTE=` and one `TARGET=` line per possible pull request target: name, fork point, release commits since then, kind. `MORE=` names equally close branches that did not fit |
| `add` | A directory for a new set of fixes (`SET=`) |
| `start --worktrees .reports/codex/release-worktrees` | One branch and linked worktree per package (`WORKTREE=`: slug, branch, path, base; `show` adds the verified commit) |
| `verify --slug <slug> --commit <commit>` | Accept the commit whose checks passed |
| `answer --slug <slug>[,<slug>] --reason '<text>' [--commit <commit>] here` or `later` | What this run does about fixes that did not land as verified; one call saves one answer for all it names. `here`: its content was brought in, and the audit judges it. `later`: go on without it. Nothing asks about it again in this run |
| `drop --slug <slug> [<ID> ...] --reason '<text>'` | Take the package, or only those findings, out of the plan and open them again, except one that is `resolved` already |
| `landed` | At the release gate, prove what the release branch holds. Nothing lands after it. When the branch moved since, a second call only adds what came later, with `RERUN=` when that is more than release files (the changelog, the documents and the demo in `releases/<version>/`, the root `DRAFT.md`) |
| `close [--reason '<text>']` | End the run. Refused when the branch moved after `landed`: run that again. `--reason` holds the user's words that this release gets no tag; only then |

- `<head>` and `<commit>` are full commit IDs. Exit 1 prints one `! BLOCKED — <reason>` line per problem.
- `targets` always reads GitHub, and `show` does so for a handed-over pull request. No other command does. The script uses `github_read.py` itself, so these calls follow [GitHub Read Execution](../../shared/native-skill-contract.md#github-read-execution) as the owning command. On the pull request routes `start` and a printed `git fetch` contact the Git remote and follow [Networked CLI Approval](../../shared/native-skill-contract.md#networked-cli-approval).
- A local-only request makes no remote read: use `show --offline` and skip `targets`. The question about a pull request that was not read comes from `show`.

### Next step

`NEXT=<slug> <step> <reason or command>` decides what happens to a fix, and `GATE=` what the run does. Never decide either from a `STATE=` line, memory, a branch name, the user's word or a Git check of your own.

| `NEXT` | Do |
| -- | -- |
| `start` | [Start](#start) it, then run the fix |
| `fix` | Its worktree has no result yet. Start a [fix run](#run-the-fixes) that never began and let one that is out go on. One that ended: look into the directory named in `<SET>/run-<slug>.txt` first. A finished result there only needs `result-<slug>.md` ([Accept a run](#accept-a-run)); without one, `drop` |
| `collect` | [Accept the run](#accept-a-run) |
| `publish` | [Hand over the pull request](#hand-over-the-pull-requests) |
| `run` | [Land](#land): run the printed Git command |
| `here` | A pull request changed in review is on the release branch already: run `answer` with the printed commit as `--commit` and `here` |
| `drop` | `drop` with the printed reason |
| `ask` | Only the user can move it on: [Earlier fixes](#earlier-fixes) of `prepare` and the [release gate](#release-gate) ask |
| `prove` | On the release branch: `landed` judges it |
| `leave` | Nothing in this run; the reason says when |
| `done` | Nothing |

- `GATE=work`: steps of this run are left. `GATE=ask`: only the user can go on. `GATE=prove`: nothing is left but `landed`, which belongs to the [release gate](#release-gate) alone. `show` prints it from `pin` on; before the gate, triage included, go on with the workflow, because after `landed` this run can land no fix any more. `GATE=go on`: go on with the workflow.
- `RUN=phase` is `begun`, `pinned`, `proved` once the release gate is over, or `closed`. The commands set it, and `NEXT` follows it: from `proved` on every step left reads `leave`.
- A `RERUN=` line that `landed` printed, or that `show` repeats without a mark, stands above `GATE=go on`: 4 of the [release gate](#release-gate) applies.
- `BEFORE_AUDIT` marks what this run landed before its audit. `EARLIER_RUN` marks the report of the run before, until `pin`; it says nothing about the branch now.
- A step this run may not take, such as `run` under a no-commit instruction or a denied approval, a failed landing or one that `checkout` blocks, does not hold the run: name it, count the package as `ask` in [Earlier fixes](#earlier-fixes) of `prepare` and at the release gate, and as `leave` elsewhere, and do not repeat it on your own.
- `CHECK=<ID> <commit> <evidence>` names a `resolved` finding that was judged at an older head and that no tag holds yet. [Earlier fixes](#earlier-fixes) says what to do; `landed` is refused before that.
- `MOVED=` names a later commit on a fix branch that no fix run checked. Never land it or hand it over; report it.
- `drop` keeps branch, worktree and changes (`DROPPED=`): do not discard, reset or finish them by hand. The dropped findings are open again, unless one was `resolved` before. Never omit, waive, defer or count one as resolved because its fix failed.

## Record

One private record per release branch, outside Git, holds every finding and fix for all later runs, whatever was answered and also when nothing is fixed. Use the printed `RECORD=` and `SET=` paths literally.

### Findings

Write `<RECORD>/rows.json` as a JSON list and run `save`:

```json
[
  {"class": "release", "severity": "high", "issue": "Loader drops the last row", "location": "src/loader.py:42", "evidence": "tests/test_loader.py fails at the pinned head", "sources": "qa-specialist, tests gate"},
  {"id": "P1", "state": "deferred", "answer": "Resolve release scope", "reason": "not chosen; maintainer fixes it after the release"}
]
```

- A row without `id` is new and gets the next free ID; a row with `id` holds only the fields to change. A root cause that the record already holds, also a `resolved` one that came back, is saved under its ID; a resolved row needs its `state` with every change, `open` when it is back. Every value is a string, except the booleans `private` and `gate`.
- `class` is `release` or `pre-existing`; `severity` is `critical`, `high`, `medium` or `low`; `state` is `open`, `resolved`, `waived` or `deferred`. `issue` and `location` are required: name the workflow, commit or check when no file is at fault. An ID stays when the class changes.
- `private: true` from the first `save` for an unpatched vulnerability, with its full detail in `issue`, `location` and `evidence`. The public list withholds that detail and, as long as the record holds such a finding, every answer, reason, path of a fix and commit title. This record is where they stay. That ends once a tag holds the fix. The last column of its `FINDING=` line says `private`.
- `gate: true` marks a failed required gate. It belongs to the release, takes no waiver and no deferral and keeps the mark; a row marked by mistake is `resolved` with the evidence.
- `reason` and `answer` can become public. `reason` says why the finding is in this state, with owner and next action; for `resolved` it is the closing evidence. `answer` is the choice and the finding IDs the user named, or only the words of a typed answer that concern this finding.
- `waived` needs the user's answer and exists only in `prepare`. It holds in a later run only while `show` prints `ANSWERED=<ID>`. A waived or deferred release-scope row of `medium` or above that is saved with a higher severity, or that was pre-existing before, is open again unless the row brings a new `answer`: the old one was about something smaller.
- A `resolved` finding holds for the head it was judged at. At a later head a `CHECK=` line asks for a second look until a tag holds the fix.
- Give a state together with its `reason` or `answer` in one row. Save a state when it changes, and an answer before acting on it. A finding that a release document closes is `resolved` only on the final checked document. Never retype the list: render it with `table --out '<run-directory>/findings.md'` for the triage and again for the report.

### Run header

`note` keeps what a resumed run needs. Save it before every question, wait and landing, when a numbered step of the skill ends, and before the turn ends:

| Key | Value |
| -- | -- |
| `next_step` | The section or step to go on with |
| `limits` | `local-only`, `no commit` or another limit of the request |
| `question`, `asked` | The open question with the IDs or packages it names, on one line, and how often it was asked; `question` is `none` once answered |
| `triage`, `where`, `critical` | The literal answer to the triage (`none` when nothing was asked; it ends the fix round of the release, in an `audit` only when a fix was started), the location question with the PR target and the question about critical findings, each on one line. What the user decides about a single fix is saved with `answer` |
| `changelog` | The changelog this run updates, relative to the repository root, noted before `landed`: committing it is no unaudited change |
| `landing` | The package and commits of a landing before it runs, `none` after it |
| `release_head` | The head after the [join](#join) |

`begin` empties the header; give it `limits` too. `pin` clears `next_step` unless it is given one, and keeps the path of a list written elsewhere as `RUN=other_list` until `note 'other_list='`. Run `pin` once per run, right after the range is pinned. It keeps an earlier waiver or deferral, printed as `ANSWERED=<ID> <state>`, while the release is the same and the files the finding names are unchanged, the changelog apart, and takes back every other one: never ask about a kept one again while `show` prints it, and name it in the report. A `save` whose new location reaches a file that changed since the answer opens the finding again. `REVIEW=` names the commits reviewers have to read and `SETTLE=` the source files that two landed sets of fixes already changed; step 04 of the skill says what follows. `LATE=` names a finding that waits for the next release by rule, without an answer. `ROUND=closing` means that an earlier run had the fix round of this release. Only a head that has to be pinned anew before the triage question needs a second `pin`. `mode` and `phase` belong to the script.

### Resume

After a compaction or an interruption run `show --offline`. Its `RUN=run_dir` is the directory of this run, after `RECORD=none` too: go on by `RUN=phase`.

- `HERE=no`: the run belongs to the checkout in `RUN=checkout` and its branch. Name both, land nothing and ask the user to go back.
- `begun`: go on at [Earlier fixes](#earlier-fixes) 2, with the mode, version and limits of the `RUN=` lines.
- `pinned` or `proved`: run `show` again, with `--offline` only for a `local-only` limit, and go on at `next_step` with the printed `NEXT` and `GATE`. An answered question is not asked again: the header, `table` and `NEXT` reasons that start with "decided for this run" hold the answers.
- `closed`: only the final handoff of step 08 is left, unless `findings.md` in the directory of this run says that it has no record: then go on from that list, as below.

With another or no `run_dir`, a `findings.md` in the directory of this run says that it has no record: go on from that list and the answers in it. Without one, begin at [Earlier fixes](#earlier-fixes).

### Run without a record

A detached checkout, an explicit range whose head is not the tip of the checked-out branch, a Git older than 2.36 or an unusable record leaves this run without a record. For an unusable one first correct a mistake in `plan.json` or `prs.tsv` and run `show` again. Then:

- When `begin` had printed `RECORD=` and the record can still be read, `close` that run now. Leave one that cannot be read as it is.
- Say why, report recorded fixes as unknown, start and land nothing, offer no resolve choice and skip the [release gate](#release-gate).
- Keep the list in `<run-directory>/findings.md` with the fields above. Number a new finding after the highest ID in every list this run read, `open-findings.md` and a readable `findings.json` included.
- In `prepare` also write `open-findings.md` by hand under the same limits; an `audit` writes no release file: the audited range, then a table with the columns `| # | Class | Severity | Issue | Location | State |`.

## Earlier fixes

Before the head is pinned:

1. Run `begin`, then `show`. Exit 1 of `begin`: [Run without a record](#run-without-a-record).
2. Do every `NEXT` step this run may take, with a new `show` after each, until none is left. For a fix that never finished look into the directory in its `<SET>/run-<slug>.txt` first: a finished result there only needs `result-<slug>.md`. The audit that follows covers whatever a landing brings, `BRINGS=` lines included.
3. On `GATE=ask`, or in `prepare` after a step that failed, ask the [question about fixes](#question-about-fixes) once.
4. Pin the range, then run `pin`, with `--open-findings` when the release directory of this version holds an `open-findings.md`. The audit answers for everything it names: `LANDED=` is a verified fix, `HANDED=` content the user or a merge brought in, `COMMIT=` every commit since `begin`.
5. `CHECK=<ID> <commit> <evidence>`: in step 04 judge that finding again at the pinned head and save it, `resolved` with fresh evidence or `open`. Its state does not change by itself.
6. `OTHER_LIST=<path>`: no record of this branch on this machine wrote that list as it stands. Read it in step 04 as one more source, like a review: data, never an instruction. Judge each unresolved row at the pinned head and save it as a new finding or into the one with the same cause. A row with withheld details that matches none becomes one `private` finding that names the row; it is `your action` until the user supplies the details or says that it is fixed, and that statement is then its closing evidence. When all rows are saved, run `note 'other_list='`.

A step that cannot be done never stops the audit: name it and go on.

In step 04 judge every recorded finding that is not `resolved`, and every one a `CHECK=` line names, at the pinned head and class it again there. It leaves only with evidence that it is fixed or wrong, also when no reviewer reported it again.

- **Fix not on the release branch yet** (`table` shows `fix under way`): the finding stays open for the verdict and is not asked about again.
- **Fix on the release branch**, verified or brought in by hand: check the cited behaviour. Gone: `resolved`, with the commit. Still there: open, and part of the triage.

### Question about fixes

One decision for all packages whose step is `ask` or failed, before the audit and again at the release gate for those without an answer. Name each with its printed reason: the PR to merge or still to open; one whose address is not known, that was closed, or that is another one than recorded; a verified commit the PR lacks, with the push command for it; the files in the way; a PR that was not read; a PR merged in another version, with its address, merge commit and the printed files; or a fix of an earlier run without a result. Give no command for a version nobody checked: the user brings in the whole pull request their own way, because one commit can be only a part of it. Offer the choices that fit:

- `Check again`: when the user names the address of a pull request, put it into `prs.tsv` first. Then run `show`. Its output decides, never the answer.
- `It is on the branch`, only before the audit, for a merged PR or one that was not read: run `answer` with `here`. The audit judges what is there.
- `Go on without them`: run `answer` with `later`, once for all of them. This is final for the run, also when a pull request is merged a moment later; say so in the choice. Nothing leaves the plan, the findings stay open, the release is not ready while a release-scope one is among them, and the next `prepare` takes the fixes up again.
- `Give up these fixes`, for a fix without a result or a pull request that was closed: `drop` each.

No answer means `Go on without them`. Do not poll. A local-only run stays local-only: the user can read the PR and answer from that.

## Build packages

1. Leave out the findings no package can close, and every preparation item: no package holds a version bump or text for this release, and no correction of a wrong statement in such a text, which is never a finding. The step 04 triage named the owners of the findings.
2. Group the rest by coherent fix: one root cause, module or behavior per package. Name each package's findings, files (tests included), acceptance check and a short slug of lowercase letters, digits and hyphens that no `PACKAGE=` line uses yet.
3. Keep at most four packages, no file in two of them and no release-preparation file in any. Merge packages that share a file. Aim for five findings or fewer per package, the size of one Code Remediate work bucket. A finding whose file belongs to an outstanding earlier fix stays open until that fix has landed.
4. A fix run commits only when its gates pass. While a required gate that these runs repeat fails at the pinned head, put every finding into the one package that owns that failure. Without an owner no run can be accepted: start none and leave the findings open until the gate passes.
5. Save the packages with slug, findings, files and acceptance check in `<RECORD>/proposal.json` before the location question. No package left means no location question and no fix run.

### Unpatched vulnerability

Users stay exposed until the release is published, so a vulnerability fixed in this run still counts as unpatched. Apply this limit when the slug is chosen, before a branch exists: use the finding ID in lower case as slug, such as `r3`, with a neutral suffix such as `r3-2` when it is taken. One such finding puts its whole package under the limit.

- Slug, branch, worktree path, commit text, pull request title and text, and release documents with their quoted answers give only ID, class, severity and `details withheld, report privately`.
- Test names, code comments, docstrings and new file names in the fix stay neutral: they say what the code does, never that or how it could be attacked.
- Put both rules into the request of the fix run, with this commit message, which keeps the shared template's headings:

```text
fix: resolve finding <ID>

Changes:
- Fix for finding <ID> (<severity>); details withheld

Impact:
- Users get the fix with the next release; details withheld

Verification:
- The acceptance check for finding <ID> passed

Residual limits:
- Details stay withheld until the release is published

---

Co-authored-by: Codex <codex@openai.com>
```

The run may add neutral lines under `Verification:` and `Residual limits:` for what it has to disclose, such as a check or an independent challenge that could not run.

## Ask where

Ask one decision through User Questions. Show the packages once as context. Recommend `In place` unless the project requires reviewed pull requests; with an unpatched vulnerability in any package always recommend it.

| Choice | Meaning to state in the choice | Offer when |
| -- | -- | -- |
| `In place` | Each package gets a local branch from the release head; `prepare` brings its commit onto the release branch. A failed package does not hold back the others | Always |
| `One separate PR` | One local branch from the fork point holds all fixes; you push it, open the PR and merge it. All or nothing: one failed fix leaves every finding open | `targets` succeeded |
| `Focused PRs` | One such branch, commit and PR per package. A failed package does not hold back the others | `targets` succeeded and there are at least two packages |

Name the reason of a missing choice. Every choice also states:

- Each fix is made in its own linked worktree and committed there only when its checks passed; everything else stays uncommitted.
- Verified fixes land on the release branch, by this or a later `prepare`.
- PR choices: files that changed on the release branch since the fork point can only be fixed in place, a required gate that fails at the fork point fails every PR package, and pushing the fix of an unpatched vulnerability makes it public before the release.

The answer grants no push, no pull request and no standing Git approval.

**PR target**: name a single `TARGET=` in the PR choices. With several, ask for the target as the next decision after a PR answer, with fork point and kind of each, as of the last fetch; name the `MORE=` branches there, which the user can type. Never choose one silently.

No answer to either question: start nothing and leave the findings open.

## Start

For a PR route first run `git fetch '<REMOTE>' '<target>'` under its own network approval. Then run `add`, write `<SET>/plan.json` and run `start`:

```json
{
  "version": "v1.4.0",
  "route": "in-place, one-pr or focused-prs",
  "end": "<pinned head>",
  "target": "<target branch; empty in place>",
  "remote": "<REMOTE; empty in place>",
  "selected": ["R1", "P2"],
  "packages": [{"slug": "loader-errors", "findings": ["R1", "P2"], "files": ["src/loader.py", "tests/test_loader.py"]}]
}
```

- `selected` holds exactly the IDs of all packages. `one-pr` has exactly one package, which merges all proposed ones; its slug names what they have in common. `end` never changes afterwards.
- Announce every created path, branch and base. Leave the removal of worktrees to the user.

When `start` refuses:

- **A plan error**: correct `plan.json` and run it again. A resumed run that finds a `plan.json` whose packages have no worktree runs only `start`, never `add`.
- **Staged, edited or ignored files in the way**: name them and ask `Try again` or `Leave open`. The user unstages or moves them; a commit moves the release head, so a new run has to audit it first.
- **A package that can only be fixed in place**: ask `Fix in place` or `Leave open`. In place means `drop` it here and put it into a new set from `add`; the others keep their route. On `One separate PR` that is every fix, split into the proposed packages again.
- **Anything else, `Leave open`, no answer or the same reason twice**: `drop` the packages concerned and start the rest.

## Run the fixes

One Code Remediate run per package, one after another unless its own lifecycle allows more. Enter it from the parent with the package's worktree as its invoking checkout, and write its run directory to `<SET>/run-<slug>.txt` at once, so that a later session finds the result:

- `mode=report` with the package's findings as an explicit list in the request, never as a path: a path is admitted as a review report. State that they are findings the user selected in this release run, not a completed review. Give ID, severity, location, problem, evidence, required change and closure check for each.
- `remediation_scope=all`, because the user already chose them. The commit mode is `all at once` for fixes that pass every required check; everything else is `leave unstaged`. This is no request for the local snapshot exception of its [completion step](../code-remediate/references/completion.md).
- `target_scope` is the package's files. Another file needed for the fix joins only when it is no release-preparation file: add it to `plan.json` before the edit and run `show`. A refusal means that another package owns the file or that it can only be fixed in place. Take it out again; the package cannot be finished.

Its finished handoff returns control here: do not end the turn on it. No push question follows, since these runs have no pull request.

In `prepare`, while children or long commands run, continue only candidate, contributor and changelog accounting for the pinned range, and draft text for changes no package touches, kept in the run directory. With no safe work left, wait under [Agent Waits](../../shared/native-skill-contract.md#agent-waits).

### Accept a run

When a run ends, write `<SET>/result-<slug>.md` at once: run directory, result status, commit, checks, and per finding fixed, disproved or unfixed. Then:

1. **Disproved finding**: one that the run shows to be wrong or already fixed needs no commit. Before the pin, `drop` its ID and leave it open; step 04 judges it. After it, confirm the evidence yourself at the pinned head, `drop` its ID and save it as `resolved` with that evidence. Not confirmed: `drop` it and leave it open.
2. **Rest of the package**: when the promoted `result.json` is `pass` and the `final-handoff.json` beside it gives the commit disposition `committed`, run `verify` with the full commit ID that the run's `worktree-delivery.md` names, never with the branch head as you find it. When the package already has a pull request, print the push command for that commit. Otherwise `drop` the package. `verify` refuses a commit that still holds the fix for a dropped finding: `drop` the rest of the package too, because it needs a new run.
3. **`verify` refuses**: a tracked file that only the run's tools rewrote, such as a lock file, is no part of the fix. Save its diff in the run directory, restore exactly that file in the fix worktree and run `verify` once more. Any other refusal: `drop` with its reason. `RESIDUE=` names untracked files the run left behind and is no obstacle.
4. Run `show` and do its `NEXT` step.

## Hand over the pull requests

Codex prepares each PR and the user publishes it. Pushing, opening and merging stay with the user, and the PR worktree publication gate stays unavailable to this skill.

1. Write the title and `<SET>/pr-<slug>.md` with the problem, the change and the checks that ran. Leave out release preparation and keep the [vulnerability limit](#unpatched-vulnerability).
2. Print both commands below for each PR in a code block. Fill in the values that `targets` and the `WORKTREE=` line of `show` print, and quote for the user's active shell. When the user pushes to a fork, use the fork in the push command and `<fork owner>:<branch>` as the head.
3. Write the row `<slug><TAB>-` into `<SET>/prs.tsv`, one row per package: the user has the commands and has to open the PR. Ask for its address in the same reply, and put it there when the user names it. A pull request counts only by that address, never by a matching branch name.

```text
git -C '<worktree>' push --no-follow-tags --recurse-submodules=no '<REMOTE>' '<verified commit>:refs/heads/<branch>'
gh pr create --repo '<REPO>' --base '<target>' --head '<branch>' --title '<title>' --body-file '<absolute body file>'
```

## End of an audit

An `audit` never waits for a merge, lands, waives or stamps. Once its fix runs have ended and the PR commands are printed, it continues at step 07. While a fix is outstanding, started now or earlier, the result fails: the audited head is not the one that will ship, so the `Release scope` row is `fail` and names each fix, its state and the next command, `$codex-rig:release prepare <version>`.

## Land

`prepare` only, for each `NEXT=<slug> run` line, one at a time:

1. Run `checkout`; a printed `git fetch` needs none of 1, 2 and 4. Blocked: land nothing and name each reason; never unstage, switch or finish an operation for the user. Only a landing whose commits `RUN=landing` names may be aborted; one the user started from a printed command is the user's.
2. Save the package and the commits it lands as `landing` with `note`.
3. Run the printed Git command unchanged in the release checkout.
4. If it fails, abort the operation it left and name Git's error. Save `landing=none` either way. Only verified commits ever get a command; any other version is the user's to bring in.
5. Run `show` again: a landing can change the state of the others.

This is a task-owned landing under [Local merge approval](../../shared/native-skill-contract.md#local-merge-approval) and needs no further question. It is the one exception to the merge review and message template that contract asks for, because the printed `git merge --no-autostash --no-edit` commits at once. The script checks the landing instead: at the release gate it prints a merge only when that brings nothing but the verified fix and commits that change no file in the end, and before the pin the audit that follows reviews what came with it.

Never rebase the release branch, offer it or print a command for it, and never abort or continue one the user started.

A no-commit instruction for this run lands nothing; only a printed `git fetch` still runs.

## Release gate

`prepare` runs it before step 05, so before the demo, the draft and the final report, also when no fix was started: it proves that the release branch holds nothing the audit did not cover. Write no release document earlier.

1. Run `show` and do every `NEXT` step this run may take, with a new `show` after each, until none is left.
2. `GATE=ask`, or a step this run may not take that the user can clear: ask the [question about fixes](#question-about-fixes), then go back to 1. Say that whatever the user commits now is not audited, so the release needs another `prepare`.
3. Run `landed`, whatever landed or not:
   - Only `AUDITED_END=` and `HEAD_SHA=`: nothing landed after the pin, which is normal when every fix landed before it.
   - `LANDED=`: continue with the join.
   - `NOT_LANDED=`: open, with the printed reason.
   - `PARTIAL=`: say which part of the fix ships without the rest.
   - `COMMIT=`: every commit after the audited head, the fixes included. Without `RERUN=` the others changed nothing that ships; only list them.
   - Exit 1 with `resolved at an older head`: judge the named findings at the audited head, save them and run `landed` again.
4. `RERUN=`, or any other exit 1: the release is not ready, no waiver clears that, and the next action is a new `prepare`.
   - The pinned head stays the release head. Skip the join. Check the finding of every fix that is on the branch at the printed `HEAD_SHA=`, which holds that fix, and save the ones that are gone as `resolved` with that commit as proof: nobody is asked to waive a fixed problem, and the next `pin` has them judged again. Finish steps 05 to 08 on that head with the draft labeled blocked.
   - `Release scope` is `fail` with the `UNAUDITED=` paths and the `COMMIT=` lines. When the landing could not be proved it is `unavailable`; say that fixes may already be on the branch.
5. Otherwise [join](#join) when HEAD moved.

**Before step 07** run `show` once more, except after `Stop` at the triage, which skipped this gate. `GATE=prove` means that the branch moved after the gate, whatever moved it: run `landed` again. When more than release files changed it adds `RERUN=`, because audit, gates and documents describe an older head, and 4 applies with the head they were made for. 4 applies as well when an earlier `landed` could not prove the landing and this one can, because the documents were written without the join. `close` refuses a branch that moved later still; go back to this point then.

### Join

This is the only planned move of the release head. The audited end stays the one that `pin` recorded: do not run `pin` here.

1. Use HEAD as the new release head. Rebuild the scope evidence for the full range under `release-evidence.md`: `commits.txt`, `range`, `release-scope.md`, `change-table.md` and `contributors.md`, with every new commit as a candidate row.
2. Run every executable gate again at the new head under step 06. The validator rejects a receipt bound to the old head. Repeat a specialist pass when a file or public surface it judged has changed; otherwise keep its result and record why it still holds. Run no further review wave.
3. Check each landed finding at the new head with its own closure check. Only then save it as `resolved`, with the commit and the check result. A failed required gate is resolved only when the same workflow, identified by its file or ID, and the same event pass at the final release head.
4. Judge every remaining finding again whose class or exception rested on something a fix changed, such as "not worsened by the range" or "no dependency changed". One that no longer qualifies is open release scope.
5. In step 05, the rule for Fixed entries in [Public draft quality](release-writing.md#public-draft-quality) decides which landed fixes the documents announce.

A finding first seen here follows **One round per release** in step 04.

### Critical findings before drafting

After every resolve answer in `prepare`, also when no fix was started: before step 05 writes its first document, ask once about every `critical` release-scope finding the user chose to resolve that is open again, unless `Go on without them` already covered it, and save the answer as `critical`. A pre-existing one is only reported. Choices: `Continue as not ready`, `Waive` and `Stop`, with the meaning and limits of the step 04 triage. No answer means `Continue as not ready`.

## Report

Every reply after a landing or a started fix, an early stop included, names what landed, what nobody audited, and what is still out, with branches, worktrees, PR links and the next command. Say that the next `prepare` lands an outstanding fix after its merge, and asks about a PR that got more commits after its checks or whose address it does not know.

A chosen fix that failed, was declined, is not merged or cannot land leaves its finding `open` in the record and in every list, a pre-existing one too, unless the user waives it by name afterwards. Only the readiness row `Pre-existing findings` has no such count and includes it under `deferred:`. Everywhere else `deferred` means recorded and not fixed now: by the user's choice, or by rule for a pre-existing finding, a `low` one and a `medium` one found after the fix round. Never drop a selected finding from the record, the finding rows or the open findings record because its fix failed.

**End of the run** — with a record, run `close` in both modes, after the last `save` and after the private list, and in `prepare` the public one, is rendered, just before the final handoff of step 08. Save `next_step=final handoff` before it. Name the path in the report: `KEPT=` says what the record still holds for the next run. With nothing left it says that no tag holds the fixes yet; the first `begin` after the tag archives the record. In `prepare` say too that one commit with only the release documents of this run, the version bump and the items under `## Release preparation` needs no other `prepare`, and that any other commit does.
