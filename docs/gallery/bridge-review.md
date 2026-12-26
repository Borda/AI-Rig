# Bridge gallery: a real `review` call

Claude Code asked Codex, through the Bridge plugin, to review the portable deadline module of `codemap-py`.

Back to the [Bridge quick start](../../plugins/bridge_cc-codex/README.md#-quick-start), the [advice example](bridge-advise.md) or the [observed costs](cost-envelopes.md).

## Offline replay with Bridge 0.20.3

<!-- gallery-record: bridge_cc-codex 0.20.3 -->

On 2026-12-25 UTC, Bridge 0.20.3 read the stored envelope below. We replayed the `review` request through `run_request` with a simulated Codex child. The child returned the recorded verdict, findings and confidence gaps and left transcript-only details empty.

- With a final `turn.completed` event, Bridge returned `complete` with the same verdict, all eight findings and confidence 0.93.
- When we removed only that event, Bridge returned `blocked` even though the child exited with code 0.

The replay made no model call. The timing, token counts and model output below still belong to the original live call.

Release 0.20.3 changed how long Bridge waits for the output of a finished child. The simulated child returns its output at once, so this replay does not exercise that wait.

## Offline replay with Bridge 0.20.2

On 2026-12-24 UTC, Bridge 0.20.2 read the stored envelope below. We replayed the `review` request through `run_request` with a simulated Codex child. The child returned the recorded verdict, findings and confidence gaps and left transcript-only details empty.

- With a final `turn.completed` event, Bridge returned `complete` with the same verdict, all eight findings and confidence 0.93.
- When we removed only that event, Bridge returned `blocked` even though the child exited with code 0.

The replay made no model call. The timing, token counts and model output below still belong to the original live call.

Since 0.20.2, a `review` call also tells Codex that reporting no findings is a valid result. The original live call did not carry that sentence, and this replay cannot show whether it would change Codex's answer.

## Offline replay with Bridge 0.20.1

On 2026-12-18 UTC, Bridge 0.20.1 read the stored envelope below. We replayed the `review` request through `run_request` with a simulated Codex child. The child returned the recorded verdict, findings and confidence gaps and left transcript-only details empty.

- With a final `turn.completed` event, Bridge returned `complete` with the same verdict, all eight findings and confidence 0.93.
- When we removed only that event, Bridge returned `blocked` even though the child exited with code 0.

The replay made no model call. The timing, token counts and model output below still belong to the original live call.

## Offline replay with Bridge 0.20.0

On 2026-12-11 UTC, Bridge 0.20.0 read the stored envelope below. We then replayed the `review` request through `run_request` with a simulated Codex child. We used the recorded verdict, findings and confidence gaps as the child’s answer and left transcript-only details empty.

- With a final `turn.completed` event, Bridge returned `complete` with the same verdict, all eight findings and confidence 0.93.
- When we removed only that event, Bridge returned `blocked` even though the child exited with code 0.

The replay made no model call. The timing, token counts and model output below belong to the original live call.

## Original live call with Bridge 0.19.0

| Field                                      | Value                                                                       |
| ------------------------------------------ | --------------------------------------------------------------------------- |
| Date (UTC)                                 | 2026-12-10 19:00                                                            |
| Verb                                       | `review` (read-only)                                                        |
| Bridge plugin version                      | 0.19.0                                                                      |
| Model                                      | `host-default` as reported; the envelope does not name the underlying model |
| Effort                                     | `medium`                                                                    |
| Wall time, measured by the caller (s)      | 141                                                                         |
| Duration reported by the bridge (s)        | 140.0                                                                       |
| Input tokens                               | 163515, of which 127744 cached                                              |
| Cache write input tokens                   | 0                                                                           |
| Output tokens                              | 6474                                                                        |
| Reasoning output tokens                    | 4807                                                                        |
| Cost (USD)                                 | not reported                                                                |
| Status                                     | `complete`                                                                  |
| Confidence reported by the bridge (0 to 1) | 0.93                                                                        |
| Files changed by Codex                     | none                                                                        |

## Request

The workspace was a fresh export that held only files committed at `56b166ef`. The bridge transcript shows that Codex ran three commands, each reading one of the three files named in the task.

```bash
python -I "${CLAUDE_PLUGIN_ROOT}/bin/bridge_call.py" review --task-file <task-file> --workspace <workspace> --effort medium --timeout-seconds 230
```

Task file, verbatim:

```text
Review the portable deadline module in plugins/codemap-py/src/codemap_py/_deadline.py (whole file, 305 lines, as of commit 56b166ef). The workspace is an export of committed files at that commit.

What it does: on hosts without SIGALRM, InterruptDeadline uses a watchdog thread that calls _thread.interrupt_main() to bound an in-process query; run_supervised bounds an index scan in a child process.

Callers for context: plugins/codemap-py/src/codemap_py/query/cli.py around lines 590-720, and plugins/codemap-py/src/codemap_py/graph.py around lines 1930-1960.

Question: find concrete correctness defects, especially races between the watchdog thread, the backstop timer, a real Ctrl-C and the settle/drain sequence in InterruptDeadline, and process cleanup gaps in run_supervised. For each finding give the file and line, the exact interleaving or input that triggers it, and the observable effect. Report only defects you can justify from the code; say so if there are none. Read only the files named here. Keep command output small.
```

## Codex output

Everything in this section was written by Codex. The text is verbatim; only the file links were shortened to `file:line`.

**Verdict:** The portable query deadline can misreport Ctrl-C and race its own hard-exit callback. The scan supervisor can leave processes running or wait indefinitely after a kill request.

**Findings:**

1. Ctrl-C becomes a timeout. A real Ctrl-C starts unwinding `work()`, then the watchdog fires before `run()` classifies the exception. The `_fired` check converts the interrupt into `DeadlineExpired`, so the query reports timeout and exits 2. `_deadline.py:246` `query/cli.py:611`
2. A watchdog interrupt can escape the cleanup retry. Ctrl-C interrupts the first `_settle()` before it sets `_settled`. The watchdog fires while the outer handler is running `_note_delivery()`, before the retry sets `_settled`. The watchdog's `KeyboardInterrupt` escapes that handler and can leave the hard-exit timer active. `_deadline.py:249`
3. The backstop and main thread can both report the timeout. `_hard_stop()` sets `_settled` and releases the lock, then the main thread resumes and enters the normal timeout handler before the backstop callback exits the process. Both paths can print the timeout and enter invocation teardown. `_deadline.py:298` `query/cli.py:637`
4. The drain can swallow a fresh Ctrl-C. If `work()` catches the watchdog interrupt and returns, `_delivered` stays false and `_drain()` spins. Pressing Ctrl-C during that spin is treated as delivery of the watchdog interrupt, and `run()` raises `DeadlineExpired`. `_deadline.py:274`
5. A work exception can bypass timeout reporting. If `work()` catches the watchdog's `KeyboardInterrupt` and raises `ValueError`, settling completes but the exception skips the final `_fired` check. The query CLI reports an index self-check failure for the expired query. `_deadline.py:243` `query/cli.py:614`
6. An interrupt can strand the direct worker. If the parent receives Ctrl-C after the child starts but before the protected wait, during the Ctrl-C grace wait, or before `_stop()` sends the signal that would end the worker, the interrupt can unwind the supervisor without stopping a child that ignores or never receives Ctrl-C. `_deadline.py:126` `_deadline.py:141`
7. The final wait has no deadline. If the OS accepts the kill request but the worker remains in an uninterruptible kernel wait, the supervisor blocks in `wait()` until the worker actually exits and emits no timeout result while blocked. `_deadline.py:146`
8. A worker can leave descendants running. Pass a command that starts a long-lived subprocess and then blocks. On Windows, terminating or killing the direct worker leaves that subprocess running while `run_supervised()` returns `None`. The descendant can continue writing to inherited output. `_deadline.py:126` `_deadline.py:141`

**Limits Codex named itself:**

- (-0.05) The interrupt schedules and process cleanup paths were traced from source without a Windows runtime reproduction.
- (-0.01) The reviewed caller excerpt does not establish whether invocation teardown deduplicates telemetry.
- (-0.01) The reviewed scan caller excerpt does not establish whether the production worker starts descendants.

## Check of the top finding

**Finding 1 holds at commit `56b166ef`.** `InterruptDeadline.run` decides between a timeout and a real Ctrl-C only by reading `self._fired`. The watchdog can still set that flag after the user's `KeyboardInterrupt` was raised and before `_settle()` marks the deadline settled.

A short script forced that interleaving by running the watchdog body (`_expire()`) just before `_settle()`, with `work()` raising `KeyboardInterrupt`:

```text
no watchdog in window: KeyboardInterrupt
watchdog fires in window: DeadlineExpired
```

The window is narrow: Ctrl-C has to land at almost the same moment as the deadline. The script forces the ordering and does not show how often it happens in practice. It ran on macOS against the class directly, while the CLI uses this path only on hosts without `SIGALRM`, such as native Windows.

Findings 2 to 8 were not checked.

## Result envelope

Redacted: the run id, the transcript path and the local workspace path. All other values are as returned.

```json
{
  "blockers": [],
  "confidence": 0.93,
  "confidence_gaps": [
    "(-0.05) The interrupt schedules and process cleanup paths were traced from source without a Windows runtime reproduction.",
    "(-0.01) The reviewed caller excerpt does not establish whether invocation teardown deduplicates telemetry.",
    "(-0.01) The reviewed scan caller excerpt does not establish whether the production worker starts descendants."
  ],
  "confidence_null_reason": null,
  "cost": null,
  "depth": 0,
  "direction": "claude_to_codex",
  "duration_seconds": 140.04920162493363,
  "effort": "medium",
  "effort_substituted": null,
  "files_touched": [],
  "findings": [
    "Ctrl-C becomes a timeout. A real Ctrl-C starts unwinding `work()`, then the watchdog fires before `run()` classifies the exception. The `_fired` check converts the interrupt into `DeadlineExpired`, so the query reports timeout and exits 2. [_deadline.py:246](<workspace>/plugins/codemap-py/src/codemap_py/_deadline.py:246) [query/cli.py:611](<workspace>/plugins/codemap-py/src/codemap_py/query/cli.py:611)",
    "A watchdog interrupt can escape the cleanup retry. Ctrl-C interrupts the first `_settle()` before it sets `_settled`. The watchdog fires while the outer handler is running `_note_delivery()`, before the retry sets `_settled`. The watchdog's `KeyboardInterrupt` escapes that handler and can leave the hard-exit timer active. [_deadline.py:249](<workspace>/plugins/codemap-py/src/codemap_py/_deadline.py:249)",
    "The backstop and main thread can both report the timeout. `_hard_stop()` sets `_settled` and releases the lock, then the main thread resumes and enters the normal timeout handler before the backstop callback exits the process. Both paths can print the timeout and enter invocation teardown. [_deadline.py:298](<workspace>/plugins/codemap-py/src/codemap_py/_deadline.py:298) [query/cli.py:637](<workspace>/plugins/codemap-py/src/codemap_py/query/cli.py:637)",
    "The drain can swallow a fresh Ctrl-C. If `work()` catches the watchdog interrupt and returns, `_delivered` stays false and `_drain()` spins. Pressing Ctrl-C during that spin is treated as delivery of the watchdog interrupt, and `run()` raises `DeadlineExpired`. [_deadline.py:274](<workspace>/plugins/codemap-py/src/codemap_py/_deadline.py:274)",
    "A work exception can bypass timeout reporting. If `work()` catches the watchdog's `KeyboardInterrupt` and raises `ValueError`, settling completes but the exception skips the final `_fired` check. The query CLI reports an index self-check failure for the expired query. [_deadline.py:243](<workspace>/plugins/codemap-py/src/codemap_py/_deadline.py:243) [query/cli.py:614](<workspace>/plugins/codemap-py/src/codemap_py/query/cli.py:614)",
    "An interrupt can strand the direct worker. If the parent receives Ctrl-C after the child starts but before the protected wait, during the Ctrl-C grace wait, or before `_stop()` sends the signal that would end the worker, the interrupt can unwind the supervisor without stopping a child that ignores or never receives Ctrl-C. [_deadline.py:126](<workspace>/plugins/codemap-py/src/codemap_py/_deadline.py:126) [_deadline.py:141](<workspace>/plugins/codemap-py/src/codemap_py/_deadline.py:141)",
    "The final wait has no deadline. If the OS accepts the kill request but the worker remains in an uninterruptible kernel wait, the supervisor blocks in `wait()` until the worker actually exits and emits no timeout result while blocked. [_deadline.py:146](<workspace>/plugins/codemap-py/src/codemap_py/_deadline.py:146)",
    "A worker can leave descendants running. Pass a command that starts a long-lived subprocess and then blocks. On Windows, terminating or killing the direct worker leaves that subprocess running while `run_supervised()` returns `None`. The descendant can continue writing to inherited output. [_deadline.py:126](<workspace>/plugins/codemap-py/src/codemap_py/_deadline.py:126) [_deadline.py:141](<workspace>/plugins/codemap-py/src/codemap_py/_deadline.py:141)"
  ],
  "incident": null,
  "model": "host-default",
  "remaining": [],
  "run_id": "<redacted>",
  "session_id": null,
  "status": "complete",
  "tokens": {
    "cache_write_input_tokens": 0.0,
    "cached_input_tokens": 127744.0,
    "input_tokens": 163515.0,
    "output_tokens": 6474.0,
    "reasoning_output_tokens": 4807.0
  },
  "transcript_path": "<redacted>",
  "verb": "review",
  "verdict": "The portable query deadline can misreport Ctrl-C and race its own hard-exit callback. The scan supervisor can leave processes running or wait indefinitely after a kill request."
}
```
