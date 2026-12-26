# Bridge gallery: a real `advise` call

Claude Code asked Codex, through the Bridge plugin, a design question about a session-start hook that reports idle git worktrees.

Back to the [Bridge quick start](../../plugins/bridge_cc-codex/README.md#-quick-start), the [review example](bridge-review.md) or the [observed costs](cost-envelopes.md).

## Offline replay with Bridge 0.20.3

<!-- gallery-record: bridge_cc-codex 0.20.3 -->

On 2026-12-25 UTC, Bridge 0.20.3 read the stored envelope below. We replayed the `advise` request through `run_request` with a simulated Codex child. The child returned the recorded verdict, findings and confidence gaps and left transcript-only details empty.

- With a final `turn.completed` event, Bridge returned `complete` with the same verdict, all three findings and confidence 0.98.
- When we removed only that event, Bridge returned `blocked` even though the child exited with code 0.

The replay made no model call. The timing, token counts and model output below still belong to the original live call.

Release 0.20.3 changed how long Bridge waits for the output of a finished child. The simulated child returns its output at once, so this replay does not exercise that wait.

## Offline replay with Bridge 0.20.2

On 2026-12-24 UTC, Bridge 0.20.2 read the stored envelope below. We replayed the `advise` request through `run_request` with a simulated Codex child. The child returned the recorded verdict, findings and confidence gaps and left transcript-only details empty.

- With a final `turn.completed` event, Bridge returned `complete` with the same verdict, all three findings and confidence 0.98.
- When we removed only that event, Bridge returned `blocked` even though the child exited with code 0.

The replay made no model call. The timing, token counts and model output below still belong to the original live call.

## Offline replay with Bridge 0.20.1

On 2026-12-18 UTC, Bridge 0.20.1 read the stored envelope below. We replayed the `advise` request through `run_request` with a simulated Codex child. The child returned the recorded verdict, findings and confidence gaps and left transcript-only details empty.

- With a final `turn.completed` event, Bridge returned `complete` with the same verdict, all three findings and confidence 0.98.
- When we removed only that event, Bridge returned `blocked` even though the child exited with code 0.

The replay made no model call. The timing, token counts and model output below still belong to the original live call.

## Offline replay with Bridge 0.20.0

On 2026-12-11 UTC, Bridge 0.20.0 read the stored envelope below. We then replayed the `advise` request through `run_request` with a simulated Codex child. We used the recorded verdict, findings and confidence gaps as the child’s answer and left transcript-only details empty.

- With a final `turn.completed` event, Bridge returned `complete` with the same verdict, all three findings and confidence 0.98.
- When we removed only that event, Bridge returned `blocked` even though the child exited with code 0.

The replay made no model call. The timing, token counts and model output below belong to the original live call.

## Original live call with Bridge 0.19.0

| Field                                      | Value                                                                       |
| ------------------------------------------ | --------------------------------------------------------------------------- |
| Date (UTC)                                 | 2026-12-10 19:03                                                            |
| Verb                                       | `advise` (read-only)                                                        |
| Bridge plugin version                      | 0.19.0                                                                      |
| Model                                      | `host-default` as reported; the envelope does not name the underlying model |
| Effort                                     | `medium`                                                                    |
| Wall time, measured by the caller (s)      | 16                                                                          |
| Duration reported by the bridge (s)        | 15.7                                                                        |
| Input tokens                               | 53768, of which 24960 cached                                                |
| Cache write input tokens                   | 0                                                                           |
| Output tokens                              | 539                                                                         |
| Reasoning output tokens                    | 105                                                                         |
| Cost (USD)                                 | not reported                                                                |
| Status                                     | `complete`                                                                  |
| Confidence reported by the bridge (0 to 1) | 0.98                                                                        |
| Files changed by Codex                     | none                                                                        |

## Request

The workspace was a fresh export that held only files committed at `56b166ef`. The bridge transcript shows that Codex ran one command, which read the file named in the task.

```bash
python -I "${CLAUDE_PLUGIN_ROOT}/bin/bridge_call.py" advise --task-file <task-file> --workspace <workspace> --effort medium --timeout-seconds 230
```

Task file, verbatim:

```text
The SessionStart hook plugins/cc_foundry/hooks/idle-worktrees.js (as of commit 56b166ef) tells the user which agent-created git worktrees look idle. It decides this in lastActivityMs (lines 112-119): the newest modification time among the worktree's top directory and the admin dir's index, HEAD and logs/HEAD, compared with a 2 hour threshold. It deliberately starts no git process, because it runs at every session start, and it only reports; it never moves or deletes anything.

Question: which kinds of real ongoing work in a worktree does this heuristic miss, so that a busy tree is reported as idle, and what is the cheapest change that closes the most important gap while still starting no git process? Rank the gaps, recommend one change, and state what it still misses. Read only that file. Keep the answer short.
```

## Codex output

Everything in this section was written by Codex, verbatim.

**Verdict:** Before reporting a candidate as idle, do a bounded filesystem walk of its checkout and stop at the first recent file or directory mtime. This starts no Git process and catches ordinary unstaged edits. It still misses read-only work, paths beyond the scan budget, and activity confined to unmonitored Git metadata.

**Findings:**

> 1. Unstaged writes are the biggest gap. Editing an existing tracked or untracked file in place leaves the root directory mtime unchanged. Creating, deleting, or atomically replacing files below the root can also leave it unchanged.
> 2. Read-only work is invisible. Code review, search, planning, and tests or builds that leave no fresh files can keep a worktree busy past the cutoff.
> 3. Git activity can be missed when it touches only unmonitored state, such as a merge message or rebase bookkeeping.

**Limit Codex named itself:**

- (-0.02) The ranking reflects the hook’s coverage and likely workflows. No workload frequencies or startup timings were measured.

## Check of the top finding

**Finding 1 holds at commit `56b166ef` for an in-place edit.** `lastActivityMs` reads the modification time of the worktree's top directory and of three files in the Git admin directory. It never looks at the files inside the worktree, and writing to an existing file does not update its parent directory's modification time.

A short script built a worktree layout on disk, set every timestamp three hours back, then appended a line to a source file and ran the real hook before and after. As a control, it then refreshed the timestamp of the Git index, which the hook does watch:

```text
untouched for 3 h: reported idle
after editing app.py in place just now: reported idle
control, after touching the admin index: not reported
```

The script ran on macOS and tested only the in-place edit. The cases of creating, deleting or replacing files in subdirectories, and findings 2 and 3, were not tested. The effect is limited to a misleading notice: the hook only reports, and its own header says that "Idle says nothing about whether a tree holds work."

## Result envelope

Redacted: the run id and the transcript path. All other values are as returned.

```json
{
  "blockers": [],
  "confidence": 0.98,
  "confidence_gaps": [
    "(-0.02) The ranking reflects the hook\u2019s coverage and likely workflows. No workload frequencies or startup timings were measured."
  ],
  "confidence_null_reason": null,
  "cost": null,
  "depth": 0,
  "direction": "claude_to_codex",
  "duration_seconds": 15.741863125003874,
  "effort": "medium",
  "effort_substituted": null,
  "files_touched": [],
  "findings": [
    "1. Unstaged writes are the biggest gap. Editing an existing tracked or untracked file in place leaves the root directory mtime unchanged. Creating, deleting, or atomically replacing files below the root can also leave it unchanged.",
    "2. Read-only work is invisible. Code review, search, planning, and tests or builds that leave no fresh files can keep a worktree busy past the cutoff.",
    "3. Git activity can be missed when it touches only unmonitored state, such as a merge message or rebase bookkeeping."
  ],
  "incident": null,
  "model": "host-default",
  "remaining": [],
  "run_id": "<redacted>",
  "session_id": null,
  "status": "complete",
  "tokens": {
    "cache_write_input_tokens": 0.0,
    "cached_input_tokens": 24960.0,
    "input_tokens": 53768.0,
    "output_tokens": 539.0,
    "reasoning_output_tokens": 105.0
  },
  "transcript_path": "<redacted>",
  "verb": "advise",
  "verdict": "Before reporting a candidate as idle, do a bounded filesystem walk of its checkout and stop at the first recent file or directory mtime. This starts no Git process and catches ordinary unstaged edits. It still misses read-only work, paths beyond the scan budget, and activity confined to unmonitored Git metadata."
}
```
