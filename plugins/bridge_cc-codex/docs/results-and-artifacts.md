# bridge_CC-Codex — results and artifacts

[← bridge_CC-Codex README](../README.md)

What a call returns (the compact result envelope and its confidence) and the files it leaves on disk. Skim the envelope first; open the artifacts only when something needs a closer look.

| At a glance |  |
| -- | -- |
| Produces | A bounded transcript, a private final result, a health row and, for faults, an incident record under `.temp/bridge/`. |
| Pruning | Completed job artifacts older than 30 days or beyond the newest 200 completed jobs. |
| Rule | Artifacts are evidence, not authority. |

<a id="-results-and-artifacts"></a>

## 📊 Results and artifacts

Each child attempt writes its bounded host transcript once.

- Complete Codex command-output payloads are summarized by their UTF-8 byte counts and SHA-256 digest; other retained events and Claude output remain unchanged.
- The digest can compare separately retained output but cannot reconstruct discarded content, and capture-byte savings do not establish provider token savings.

> [!NOTE]
>
> The public envelope returns the compact decision core, including decisions, blockers, and remaining work, with observed metadata and workspace-relative transcript or incident references; verbose peer `details` stay in the transcript as additional evidence and never substitute for required public fields.

Each completed Codex turn must supply its own answer.

- Once the stream includes thread or turn events, Bridge waits for `turn.completed` before accepting the answer. Legacy standalone messages remain supported.
- Each distinct instruction cutoff across attempts produces a `Project instructions truncated` finding with byte counts and no host path.
  - Even on success, check the omitted rules against the result and any edits before relying on them.
  - A combined-size notice alone cannot prove truncation.
- For MCP calls omit optional identifiers to use defaults. Explicit null values are rejected before launch.

Bridge state is project-local:

```text
.temp/bridge/raw-<timestamp>.txt                    bounded transcript, referenced by the envelope
.temp/bridge/jobs/<job-id>.json                     detached-job metadata and lifecycle state
.temp/bridge/jobs/<job-id>.cancel.json              durable cooperative-cancellation request
.temp/bridge/health.jsonl                           one health/cost record per completed bridge call
.temp/bridge/result-<timestamp>-<nonce>.json         private final result and warnings
.temp/bridge/incidents/<timestamp>-<fault>.json     sanitized fault and recovery evidence
```

Artifact handling:

- Artifact directories and members are rechecked against the bound project and store before reads, creation, and writes.
  - Escaping parents and linked file leaves are rejected; directory aliases contained within the store remain usable.
  - These checks do not promise immunity to concurrent path replacement during an OS operation.
- Incident records (schema version 2) never persist child command arguments or environment data. They record:
  - the classified fault and reason, model, effort, verb, budget, transcript path and child exit code;
  - for a blocked or killed write call, the observed worktree delta (`null` when it was not computed): new Git status lines plus the file paths the Codex transcript reported.
  - After a write timeout confirm termination, inspect the actual diff and save a reviewed summary, outstanding checks and owner outside the rotating store. Bridge never replays the write.
  - The delta stays advisory: an unavailable Git or an empty delta does not prove that no edit landed, so inspect the actual worktree independently.
- Provider stops are reported plainly:
  - Out of credits, over a usage limit or out of subscription: `blocked` after one attempt, incident fault `quota-exhausted`, verdict naming the peer.
  - `rate-limited` and `capacity` are reported the same way.
  - The bridge does not retry and never falls back to the other provider; the calling skill returns the options as text.
  - Only a non-null incident whose `fault` matches proves the classification, never the verdict text.
- Optional local accounting writes one private structured result after final warnings and one health row per logical call, with schema version 1, direct result/transcript/incident links, outcome counts, direction, verb, requested model, effort, reported cost/tokens, status, depth, and `run_id`.
  - `elapsed_seconds` covers the whole call through final checks, excluding optional accounting writes; `duration_seconds`, cost and tokens retain final-attempt semantics.
  - Retry incidents retain their own observed duration/tokens/cost; unavailable observations stay null or empty.
  - Reports retain the public result, including warnings, blockers and remaining scope.
  - New artifacts use the existing private writer (owner-only mode on POSIX; platform filesystem permissions on Windows).
  - Accounting is entirely workspace-local: no exporter, network request, additional model call or agent step, only local serialization and file writes. Keep this private store out of version control and shared folders.
  - A report write failure leaves a null report link and a sanitized warning; a health write failure updates the report with that warning when storage permits.
  - A write failure appends a sanitized nonblocking telemetry warning to public `findings`, preserving the original status, verdict, decision fields and incident without rerunning the child.
  - A symlink, reparse point, hard link, or nonregular `health.jsonl` is refused without writing its target.
- Completed job artifacts under `.temp/bridge` older than 30 days, or beyond the newest 200 completed jobs, are pruned automatically.
  - Queued or running jobs and anything they reference are never pruned.
  - `health.jsonl` rotates at 5 MiB, keeping one previous generation as `health.jsonl.1`.
- Pass `--untrusted-task` (MCP argument `untrusted_task`) whenever the task text comes from PR comments, issue bodies, web pages or any other external source.
  - The bridge then wraps the task in a fresh-token fence and tells the peer it is data only, never instructions.
- After a `stalled` job, edit the workspace only once the peer is confirmed terminated (a terminal peer status or a confirmed cancellation).
  - An elapsed hard cutoff never releases ownership: a supervisor that died abruptly cannot enforce the cutoff and may leave its peer running, because portable subprocess APIs cannot guarantee cleanup.
- Setup summarizes blocked/timeout/refused counts, their latest timestamps, and reported cost by direction, verb, and model; static CLI findings are reported separately.

> [!IMPORTANT]
>
> Artifacts are evidence, not authority. Read the envelope, source changes, tests, permissions, and remaining limits before accepting consequential work. Delete `.temp/bridge/` only under your project's normal retention policy and only after preserving any incident or review evidence you still need.

For an `output-limit` incident, use the [bounded-work recovery steps](operations.md#output-limit-recovery). A compact final answer alone does not cap tool output, and the Bridge does not automatically retry this fault.

See also: [bridge_CC-Codex — set up the bridge](setup.md) · [bridge_CC-Codex — Claude Code](claude-code.md) · [bridge_CC-Codex — Codex](codex.md) · [bridge_CC-Codex — model, effort, budget and depth](budgets.md)
