# Cost and time envelopes

<!-- gallery-record: none -->

Back to the [Bridge quick start](../../plugins/bridge_cc-codex/README.md#-quick-start), the [review example](bridge-review.md) or the [advice example](bridge-advise.md).

What plugin workflows and Bridge calls used in real runs: tokens, list-price cost, wall time, dates and models.

The figures come from records that already existed on the maintainer's machine for work on this repository. No run was made to produce them. Collected on 2026-12-10.

Read them as observed examples, not as a forecast or a bill. Samples are small, the tasks differ from run to run, and the plugins changed during the window.

## How to read the cells

- `12.0 (3.0–40.0)` is the median, then the lowest and highest run. Each column takes its own median, so one row does not describe one single run.
- `no median (a and b)` means two runs. A single value means one run. No median is given below three runs, and three or four runs are a weak sample.
- Cost is Anthropic public list price in USD, computed from recorded tokens with the price table in the Foundry cost analyzer (checked 2026-10-08). A subscription or negotiated rate gives a different amount.

## Claude Code workflows

Interactive runs started by a typed slash command, 21 in total.

### Cost and time

| Workflow (command)     | Runs (count) | Run dates (UTC)          | Cost (USD, list price)     | Wall time (min)            | Waiting for the user (min) | Wall time minus user wait (min) |
| ---------------------- | ------------ | ------------------------ | -------------------------- | -------------------------- | -------------------------- | ------------------------------- |
| `/foundry:investigate` | 4            | 2026-11-12 to 2026-12-07 | 1.87 (0.80–3.07)           | 8.4 (1.7–17.9)             | 1.2 (0.0–5.2)              | 7.2 (1.7–12.7)                  |
| `/develop:fix`         | 3            | 2026-11-12 to 2026-11-30 | 2.76 (0.83–3.85)           | 12.0 (7.6–12.8)            | 0.0 (0.0–1.3)              | 12.0 (6.3–12.8)                 |
| `/foundry:brainstorm`  | 3            | 2026-11-18 to 2026-11-19 | 1.22 (0.50–6.60)           | 48.7 (3.9–381.8)           | 28.5 (2.5–381.1)           | 1.4 (0.7–20.2)                  |
| `/foundry:distill`     | 3            | 2026-11-18 to 2026-12-09 | 2.48 (2.28–2.81)           | 32.4 (5.1–130.0)           | 25.4 (0.0–120.7)           | 7.0 (5.1–9.3)                   |
| `/foundry:manage`      | 3            | 2026-11-13 to 2026-11-26 | 2.46 (0.44–4.38)           | 10.5 (0.2–13.2)            | 0.3 (0.0–3.4)              | 7.1 (0.2–12.9)                  |
| `/develop:debug`       | 2            | 2026-11-12               | no median (7.95 and 11.02) | no median (51.0 and 217.2) | no median (0.0 and 152.9)  | no median (51.0 and 64.3)       |
| `/develop:feature`     | 1            | 2026-11-16               | 82.97                      | 76.2                       | 0.0                        | 76.2                            |
| `/foundry:audit`       | 1            | 2026-11-10               | 206.06                     | 64.4                       | 4.7                        | 59.8                            |
| `/foundry:profile`     | 1            | 2026-11-24               | 0.55                       | 1.0                        | 0.1                        | 0.9                             |

### Tokens per run

| Workflow (command)     | Runs (count) | Uncached input (thousand tokens) | Output (thousand tokens)   | Cache read (million tokens) | Cache write (million tokens) |
| ---------------------- | ------------ | -------------------------------- | -------------------------- | --------------------------- | ---------------------------- |
| `/foundry:investigate` | 4            | 72.5 (0.0–153.1)                 | 26.4 (12.2–46.5)           | 2.96 (1.69–4.50)            | 0.15 (0.13–0.21)             |
| `/develop:fix`         | 3            | 0.1 (0.0–0.1)                    | 45.2 (13.4–52.9)           | 8.50 (4.15–8.52)            | 0.23 (0.07–0.38)             |
| `/foundry:brainstorm`  | 3            | 0.0 (0.0–83.9)                   | 11.6 (5.7–125.8)           | 2.44 (0.83–16.16)           | 0.27 (0.03–0.46)             |
| `/foundry:distill`     | 3            | 0.1 (0.1–0.1)                    | 32.4 (30.0–35.6)           | 3.71 (3.64–3.79)            | 0.36 (0.27–0.51)             |
| `/foundry:manage`      | 3            | 0.1 (0.0–119.8)                  | 37.4 (1.2–43.5)            | 5.23 (0.10–10.75)           | 0.24 (0.10–0.35)             |
| `/develop:debug`       | 2            | no median (155.2 and 174.2)      | no median (95.7 and 140.4) | no median (16.44 and 30.60) | no median (0.53 and 0.79)    |
| `/develop:feature`     | 1            | 3,125.8                          | 1,089.2                    | 103.39                      | 2.55                         |
| `/foundry:audit`       | 1            | 5,493.8                          | 1,900.0                    | 283.29                      | 13.77                        |
| `/foundry:profile`     | 1            | 0.0                              | 6.8                        | 1.39                        | 0.08                         |

### Models and shape of a run

| Workflow (command)     | Models (share of the workflow's total USD)                | API requests per run (count) | Subagents per run (count) | Runs ended by a follow-up prompt (count of runs) | Runs ended by typing the same command again (count of runs) |
| ---------------------- | --------------------------------------------------------- | ---------------------------- | ------------------------- | ------------------------------------------------ | ----------------------------------------------------------- |
| `/foundry:investigate` | Sonnet 5.5 62%, Fable 5.2 38%                             | 22 (14–31)                   | 0 (0–0)                   | 2 of 4                                           | 0 of 4                                                      |
| `/develop:fix`         | Opus 5.5 53%, Sonnet 5.5 47%                              | 49 (19–53)                   | 1 (0–1)                   | 2 of 3                                           | 0 of 3                                                      |
| `/foundry:brainstorm`  | Sonnet 5.5 55%, Opus 5.5 34%, Fable 5.2 11%               | 10 (4–125)                   | 0 (0–3)                   | 1 of 3                                           | 2 of 3                                                      |
| `/foundry:distill`     | Opus 5.5 51%, Sonnet 5.5 49%                              | 35 (34–42)                   | 2 (1–3)                   | 2 of 3                                           | 0 of 3                                                      |
| `/foundry:manage`      | Sonnet 5.5 45%, Opus 5.5 39%, Fable 5.2 16%               | 42 (2–51)                    | 0 (0–2)                   | 2 of 3                                           | 1 of 3                                                      |
| `/develop:debug`       | Opus 5.5 45%, Sonnet 5.5 37%, Fable 5.2 17%               | no median (118 and 167)      | no median (1 and 1)       | 1 of 2                                           | 0 of 2                                                      |
| `/develop:feature`     | Opus 5.5 54%, Fable 5.2 42%, Sonnet 5.5 4%                | 515                          | 8                         | 1 of 1                                           | 0 of 1                                                      |
| `/foundry:audit`       | Opus 5.5 53%, Fable 5.1 33%, Sonnet 5.5 11%, Fable 5.2 3% | 1,203                        | 28                        | 1 of 1                                           | 0 of 1                                                      |
| `/foundry:profile`     | Sonnet 5.5 100%                                           | 14                           | 0                         | 1 of 1                                           | 0 of 1                                                      |

### Not measured

`/oss:review`, `/oss:resolve`, `/develop:review` and `/foundry:calibrate` have no invocation in the transcripts used here, so this page gives no figure for them.

## Bridge calls: Claude Code to Codex

These come from the Bridge's own local accounting records for this project, one record per call, small calls included.

Codex reports neither a cost nor a model name to the Bridge, so this table has no USD column and no model breakdown. Nearly all calls asked for the host's default Codex model.

| Bridge call (verb) | Calls (count) | Call dates (UTC)         | Time per call (min) | Outcome (count of calls)                            |
| ------------------ | ------------- | ------------------------ | ------------------- | --------------------------------------------------- |
| `bridge:review`    | 1,635         | 2026-10-11 to 2026-12-10 | 1.2 (0.0–17.8)      | complete 1,312, partial 277, blocked 31, timeout 15 |
| `bridge:implement` | 454           | 2026-10-10 to 2026-12-06 | 11.5 (0.0–47.3)     | partial 258, complete 168, blocked 15, timeout 13   |
| `bridge:advise`    | 91            | 2026-10-20 to 2026-12-03 | 1.3 (0.1–13.6)      | complete 78, timeout 5, blocked 5, partial 3        |

| Bridge call (verb) | Calls with token counts (count) | Input, cached included (million tokens) | Cached part of input (million tokens) | Output (thousand tokens) |
| ------------------ | ------------------------------- | --------------------------------------- | ------------------------------------- | ------------------------ |
| `bridge:review`    | 1,558                           | 0.13 (0.05–11.49)                       | 0.09 (0.00–11.12)                     | 2.3 (0.2–39.1)           |
| `bridge:implement` | 433                             | 4.31 (0.09–35.38)                       | 4.19 (0.06–35.06)                     | 23.6 (0.6–105.8)         |
| `bridge:advise`    | 84                              | 0.03 (0.03–3.52)                        | 0.01 (0.00–3.42)                      | 3.1 (0.0–25.1)           |

Reading these two tables:

- Time and outcome cover all 2,180 recorded calls.
- The token table leaves out 105 of them, because at least one attempt has no token count (36 complete, 34 blocked, 33 timeout, 2 partial), so token figures say little about calls that timed out or were blocked.
- A call that retried counts once, with its attempts added together.
- A `partial` or `complete` outcome is the peer's own status, not a check that the answer was right.

## Bridge calls: Codex to Claude

The reverse direction has very few records. Cost here is the amount the Claude CLI reported for the call, not a figure computed from the price table.

| Bridge call (verb) | Calls (count) | Call dates (UTC) | Model (name)            | Cost (USD, reported) | Time per call (min) | Uncached input (thousand tokens) | Cache write (thousand tokens) | Cache read (thousand tokens) | Output (thousand tokens) | Outcome (count of calls) |
| ------------------ | ------------- | ---------------- | ----------------------- | -------------------- | ------------------- | -------------------------------- | ----------------------------- | ---------------------------- | ------------------------ | ------------------------ |
| `review`           | 3             | 2026-10-30       | not recorded            | 0.49 (0.44–0.86)     | 1.4 (0.9–1.8)       | 0.0 (0.0–0.0)                    | 40.2 (39.7–77.3)              | 125.9 (123.0–264.6)          | 7.2 (4.7–9.7)            | partial 3                |
| `advise`           | 1             | 2026-11-12       | Opus 5.5 (1 of 1 calls) | 0.08                 | 0.1                 | 0.0                              | 9.2                           | 0.0                          | 0.2                      | complete 1               |

## Plugin setup, headless

For comparison, the non-interactive plugin setup commands (48 runs). These are maintenance commands, not flagship workflows.

| Command (name)    | Runs (count) | Run dates (UTC)          | Cost (USD, list price) | Wall time (min) | Waiting for the user (min) | Wall time minus user wait (min) |
| ----------------- | ------------ | ------------------------ | ---------------------- | --------------- | -------------------------- | ------------------------------- |
| `/develop:setup`  | 12           | 2026-11-17 to 2026-12-09 | 0.27 (0.12–0.33)       | 0.2 (0.1–0.4)   | 0.0 (0.0–0.0)              | 0.2 (0.1–0.4)                   |
| `/foundry:setup`  | 12           | 2026-11-17 to 2026-12-09 | 0.49 (0.42–0.53)       | 0.6 (0.5–0.8)   | 0.0 (0.0–0.0)              | 0.6 (0.5–0.8)                   |
| `/oss:setup`      | 12           | 2026-11-17 to 2026-12-09 | 0.27 (0.11–0.33)       | 0.2 (0.1–0.3)   | 0.0 (0.0–0.0)              | 0.2 (0.1–0.3)                   |
| `/research:setup` | 12           | 2026-11-17 to 2026-12-09 | 0.27 (0.13–0.32)       | 0.2 (0.1–0.3)   | 0.0 (0.0–0.0)              | 0.2 (0.1–0.3)                   |

| Command (name)    | Runs (count) | Uncached input (thousand tokens) | Output (thousand tokens) | Cache read (million tokens) | Cache write (million tokens) |
| ----------------- | ------------ | -------------------------------- | ------------------------ | --------------------------- | ---------------------------- |
| `/develop:setup`  | 12           | 0.0 (0.0–0.0)                    | 1.5 (0.6–2.5)            | 0.17 (0.08–0.47)            | 0.06 (0.02–0.07)             |
| `/foundry:setup`  | 12           | 0.0 (0.0–0.0)                    | 5.5 (4.8–6.9)            | 0.57 (0.38–0.86)            | 0.09 (0.08–0.10)             |
| `/oss:setup`      | 12           | 0.0 (0.0–0.0)                    | 1.3 (0.8–2.5)            | 0.19 (0.08–0.39)            | 0.06 (0.02–0.07)             |
| `/research:setup` | 12           | 0.0 (0.0–0.0)                    | 1.4 (1.2–2.2)            | 0.16 (0.08–0.39)            | 0.06 (0.02–0.06)             |

| Command (name)    | Models (share of the command's total USD) | API requests per run (count) | Subagents per run (count) | Runs ended by a follow-up prompt (count of runs) | Runs ended by typing the same command again (count of runs) |
| ----------------- | ----------------------------------------- | ---------------------------- | ------------------------- | ------------------------------------------------ | ----------------------------------------------------------- |
| `/develop:setup`  | Sonnet 5.5 100%                           | 3 (2–7)                      | 0 (0–0)                   | 0 of 12                                          | 0 of 12                                                     |
| `/foundry:setup`  | Sonnet 5.5 100%                           | 7 (5–10)                     | 0 (0–0)                   | 0 of 12                                          | 0 of 12                                                     |
| `/oss:setup`      | Sonnet 5.5 100%                           | 4 (2–6)                      | 0 (0–0)                   | 0 of 12                                          | 0 of 12                                                     |
| `/research:setup` | Sonnet 5.5 100%                           | 3 (2–6)                      | 0 (0–0)                   | 0 of 12                                          | 0 of 12                                                     |

## Method

### Where a run starts and ends

- A run starts at a typed slash command in a Claude Code session transcript of this project.
- It ends before the next prompt the user types or the next slash command, or at the end of the session. `/compact` and `/model` do not end it, because they give no new task.
- Answers to the workflow's own questions, background-task notifications and messages from subagents stay inside the run.
- A skill that the model started by itself is not counted as a run.
- The single `/foundry:audit` run includes three `/model` switches made a few minutes after it started. Several of its subagents kept working after the follow-up prompt that ended the run, and their full cost is counted.
- Aborted or very short runs are kept, including a run that ended because the same command was typed again. Such a run pulls its row's median down. Nothing was filtered by outcome, and the figures do not show whether a run succeeded.

### What is counted

- Every API request of the main conversation inside the run, deduplicated by message id.
- The whole transcript of every subagent that started inside the run, including work it finished after the run's last main-conversation step.
- Advisor requests recorded inside those transcripts, priced at the advisor model.
- Not counted: Codex usage spent through the Bridge (it is in the Bridge tables), and work done by other sessions.

### How time is measured

- Wall time runs from the command to the last recorded activity of the main conversation or of its subagents.
- Waiting for the user is the time a question or plan approval sat unanswered, plus any pause before a `/compact` or `/model` typed in the middle of a run. A subagent may have been working during part of that wait.
- The remainder is not pure compute. It includes permission prompts, which transcripts do not time separately, as well as rate-limit pauses and machine sleep.

### Tools

Pricing, token classes and transcript parsing reuse `cost_analyzer.py` from the Foundry plugin, the analyzer behind `/foundry:profile`. Bridge figures come from `bridge_usage.py --calls` in the Bridge plugin.

## Limits

- A follow-up prompt ends a run even when the same work continues afterwards. Where a run in the shape table ended by a follow-up prompt, treat cost and time as a lower bound for the whole task.
- A command typed late in a long session carries that session's context, which raises cache-read and cache-write cost compared with a fresh session.
- All runs are from one maintainer working on one repository. Repository size, task scope, model choice and effort settings all move the numbers.
- The window is limited to transcripts and accounting records still on disk: workflow runs from 2026-11-10 to 2026-12-09.
