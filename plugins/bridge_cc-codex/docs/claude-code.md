# bridge_CC-Codex — Claude Code

[📖 bridge_CC-Codex README](../README.md)

How to install the bridge for Claude Code and use `/bridge:advise`, `/bridge:review` and `/bridge:implement`. A good first call is `/bridge:advise`, because it is read-only; add the others as you get comfortable.

| At a glance |  |
| -- | -- |
| Install | `claude plugin install bridge@borda-ai-rig`, then `/bridge:setup`. |
| Invocation | `/bridge:implement`, `/bridge:advise`, `/bridge:review`; detached jobs through `/bridge:status`, `/bridge:result`, `/bridge:cancel`. |
| MCP | Required for Codex → Claude Code and full bidirectional use, not for Claude Code → Codex-only use. |

<a id="-install-for-claude-code"></a>

## 📦 Install for Claude Code

The Codex-facing MCP surface has five tools: `bridge_implement`, `bridge_advise`, `bridge_review`, the zero-provider read-only `bridge_status`, and `bridge_bind_workspace`. MCP is required for Codex → Claude Code and full bidirectional use, but not for Claude Code → Codex-only use.

Add the AI-Rig marketplace and install `bridge_CC-Codex`:

```bash
claude plugin marketplace add Borda/AI-Rig
claude plugin install bridge@borda-ai-rig
```

Start a fresh Claude Code session after installation. To inspect without changing anything, run the credential-free check:

```text
/bridge:setup action=check
```

Plain `/bridge:setup` is not a check: it defaults to `action=all target=peer scope=auto live=prompt`, the full end-to-end, approval-bound lifecycle:

1. Check the installed payload and native CLI capabilities.
2. Propose safe configuration or repair.
3. Apply only the approved exact operations.
4. Separately offer provider-owned authentication when needed.
5. Verify each applicable evidence level.

> [!NOTE]
>
> It never captures sensitive login material or claims readiness beyond the evidence returned.

Use the canonical syntax above; the legacy `--live` and `--direction` forms are accepted only for one release and are normalized to the same approval boundaries:

```text
/bridge:setup action=verify-live target=peer live=required
```

<a id="-use-from-claude-code"></a>

## ⚡ Use from Claude Code

Invoke the namespaced skills directly. Pass a concrete task or question and select the model and effort when the host default is not appropriate:

```text
/bridge:implement --model <codex-model> --effort <effort> --timeout-seconds 600 "Run the focused test and fix the smallest verified defect."
/bridge:advise --model <codex-model> --effort <effort> --timeout-seconds 120 "Which files own this behavior, and what evidence should I collect first?"
/bridge:review --model <codex-model> --effort <effort> --timeout-seconds 300 "Review the current diff for correctness, regressions, and missing tests."
```

For write-capable dispatch, caller approval means the user's approval of the exact task, absolute workspace, and network mode.

- A direct `/bridge:implement` invocation supplies that approval.
- An orchestrating skill or subagent may reuse a recorded user decision covering its task set, launch directory, and network mode (`none` unless named); cite that decision in the brief.
- Otherwise obtain the missing user approval before dispatch; a subagent without that approval returns `blocked`.

The verb skills accept the bridge's task text and these caller-selected fields:

| Applies to | Fields and behavior |
| -- | -- |
| All verbs | `--timeout-seconds`, `--run-id`, and `--workspace`. Omitted budget uses the per-verb default (`advise` 120 seconds, `review` 300 seconds, `implement` 600 seconds); recursion depth is transport-owned and cannot be lowered by a caller. |
| All verbs | `--task-file PATH` instead of inline task text; `--untrusted-task` when any task source is external. The reverse MCP tools use the optional boolean `untrusted_task=true`. |
| `implement` | `--background` and `--session-id`. A write-capable implementation is never automatically retried after timeout because its process may already have changed the worktree. |
| `advise`, `review`, `implement` | `--network none\|github-read` (default `none`; caller opt-in, Codex peer only). |
| `review` | `--split-file PATH` and `--partition-file PATH`; see [Review splitting and partitioning](#review-splitting-and-partitioning) below. |
| `advise` and `review` | May receive one bounded retry at the next lower supported effort tier, so the retry can finish within the same budget. |

### Review splitting and partitioning

`--split-file PATH` (Claude to Codex only) runs one to three narrow review tasks from a JSON array in parallel through `bin/bridge_split.py`, each an ordinary review call, and returns one envelope:

- Its scopes always run on the default model without network, so `--model` or `--network github-read` needs the single review.
- `complete` only when every scope completed, `partial` when some did, otherwise the shared failure status.
- The wall time is that of one call and the soft budget stays at most 230 seconds.
- A scope that timed out, was blocked or errored is a gap and is never resent.
- A scope that never exits is stopped at a backstop below the 595 second caller limit, and the top-level `incident` names a quota-exhausted scope's record.
- `confidence` is the lowest scope score only when every scope has one.
  - No wave of a multi-wave partition carries one.
  - The caller derives the partition score from every wave's `splits` rows only when every group is scored and no files were skipped, see `rules/envelope.md` §Confidence.

`--partition-file PATH` (a JSON object with `task` and an `A..B` range, an `against` commit for the tracked working-tree diff or a `paths` list of explicit files, including named untracked files) partitions a scope too large for one call:

- The range or commit is resolved at the start of every wave, files are packed by lines into groups, three groups run per call as one `--wave`, and the envelope adds `wave`, `waves`, `groups`, `partition_digest` and `skipped`.
- A completed wave with later groups or skipped files reports `partial`, later waves pass `--expect-digest`, and the number of waves is not capped.
- Files with no line count or no reviewable content (binary, `-diff`, an unusable name, a submodule, a changed file Git hides) are listed in `skipped` and reviewed by no group.
- Listing the files may take 15 seconds plus a fifth of `--timeout-seconds` before the partition is refused. Time past 15 seconds is taken from the soft budget of that wave's scopes, at most a twelfth of it, and the envelope's `timeout_seconds` names the budget they had.

For a large, separable review, start with a partition.

Use explicit scopes to keep cross-file obligations together.

A scope with a mismatched identity, malformed result or conflicting exit becomes an error row. Retain the other scopes’ findings and have the parent verify each uncovered obligation once before accepting the review.

### Task text and timing

- Pass task text with `--task`, or with `--task-file <path>` for unauthored text or when it contains a backtick, `$`, double quote, backslash or a flag-shaped token.
  - On native Windows always use `--task-file`, including with `bin/python.cmd`, so task text never reaches batch argument expansion.
  - The two sources are mutually exclusive, and the file must be a regular file of at most 64 KiB, inside the workspace or at a path printed by `bin/bridge_task_path.py --workspace <workspace>`.
- The verb skills send pointers for content the peer can read (`path:start-end`; a Git range or SHA for the Codex peer only, since the Claude peer has no shell) and inline the rest.
  - Inline or pointed to, only content the user or task put in scope goes to the peer, never secrets or credentials, with private data redacted.
  - Contributed (fork) diffs and other external text stay inline under `--untrusted-task`; `--partition-file` still names workspace files.
- A caller-supplied task file is passed through unchanged and never deleted.
  - For text moved out of `--task`, the skill uses `bridge_task_path.py` to select a unique host-temporary path outside the selected workspace, creates it with Write, then cleans up only its own file as best effort after the call returns.
  - Never reconstruct unauthored text with a shell heredoc, echo or printf.
- Set `--untrusted-task` whenever task text comes from PR comments, issue bodies, web pages or any external source, including scratch and caller-supplied task files.
  - The transport wraps it in a fresh-token data-only fence; preserve a caller's designation.
- Worst-case wall time is `2 × (1.2 × --timeout-seconds + 9 seconds)` for `advise` and `review`, including one same-budget lower-effort retry and per-attempt termination/drain.
  - For `implement`, which never retries, it is `1.2 × --timeout-seconds + 9 seconds`.
- Foreground calls set Bash `timeout` at least 20 seconds above that figure.
  - Synchronous skill/subagent callers use at most 230 seconds for `advise`/`review` or 470 seconds for `implement`, with Bash `timeout` 595 seconds; never background these callers or silently replace an incompatible caller-supplied budget.
  - Other callers use background Bash when the worst case can reach the ~10 min foreground cap or independent work can continue.
- A `status=error` object (exit 2) is a refused invocation, such as passing both `--task` and `--task-file`: fix the invocation rather than retrying it unchanged.

### Detached jobs

| At a glance |  |
| -- | -- |
| Use when | Long-running `implement` work. |
| Invocation | `/bridge:status`, `/bridge:result`, `/bridge:cancel` with the job identifier. |
| Scope | Claude Code → Codex `implement` only. |

A finished job must match its original run ID, direction and verb before delivery or late cancellation. A legacy record missing request identity cannot establish completion.

Long-running implementation work may be detached. Use the job identifier printed by the bridge to inspect or stop it — one check when you have a reason to look, never a polling loop; any state other than `queued`, `running` or `cancel_requested` is final:

```text
/bridge:status [--workspace PATH] <job-id>
/bridge:result [--workspace PATH] <job-id>
/bridge:cancel [--workspace PATH] <job-id>
```

Pass the same `--workspace` the originating call used; when it omitted the option, pass the absolute directory it ran from, never `.`, since a different or omitted value resolves to another workspace and reports `missing`. Job states:

| State | Meaning |
| -- | -- |
| `queued`, `running` | Not final; check again only when there is a reason to. |
| `cancel_requested` | Not final: the supervisor and any write-capable child are still being torn down; ends as `cancelled`. |
| `finished` | The job completed; read it with `/bridge:result`. |
| `cancelled` | Cancellation completed. |
| `failed` | The supervisor itself errored; its error is returned. An `implement` job may already have edited files. |
| `stalled` | The supervisor is gone, or the job is still queued after 120 seconds. Route to `/bridge:result`. |
| `missing` | No such job in this workspace: a wrong workspace, a job that never existed, or one already pruned. |

> [!WARNING]
>
> On Windows, `stalled` may never appear after supervisor PID reuse.

- Retain the launch budget and dispatch time (`--timeout-seconds`, default 600 seconds for `implement` when omitted).
- Stop waiting at `--timeout-seconds` × 1.2 + 9 seconds termination/drain + 120 seconds startup grace, measured from dispatch, then read `/bridge:result`.
- Report incomplete work if no result exists; that deadline does not prove the child stopped or release its paths for editing.

> [!NOTE]
>
> Background execution and lifecycle controls are available only for Claude Code → Codex `implement`.
>
> - `advise` and `review` are ephemeral calls without job records; the Claude skills run them as background Bash calls (`run_in_background: true`) when the budget can reach the ~10 min foreground cap or the caller has independent work, so the host shows a task row and a completion notification at no extra model cost.
> - Every Claude skill reply ends with one usage line copied from the envelope (`codex <model>/<effort> · in … (cached …) · out … · N s`).
> - The Codex → Claude MCP transport does not expose reverse background requests or separate status/result/cancel skills.

After an implementation returns:

1. Re-read every path in `files_touched[]` before making another edit.
2. Do not edit paths named by a still-running implementation task; the job record is the coordination boundary.

### Session continuation

Session continuation is also limited to Claude Code → Codex `implement`:

- Pass the explicit session identifier returned by a prior implementation.
- Keep the same workspace.
- Never use a “most recent session” selector.
- Advice and review always start fresh ephemeral Codex runs.
- The reverse MCP path does not resume Claude sessions.

See also: [bridge_CC-Codex — set up the bridge](setup.md) · [bridge_CC-Codex — Codex](codex.md) · [bridge_CC-Codex — model, effort, budget and depth](budgets.md) · [bridge_CC-Codex — results and artifacts](results-and-artifacts.md)
