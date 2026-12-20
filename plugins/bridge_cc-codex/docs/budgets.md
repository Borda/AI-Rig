# bridge_CC-Codex — model, effort, budget and depth

[← bridge_CC-Codex README](../README.md)

How to choose the model and effort, and how the time and output budgets and the recursion depth limit work. The defaults are a sensible place to start; set a model or effort only when you have a reason to.

| At a glance |  |
| -- | -- |
| Soft budget | Two minutes for `advise`, five minutes for `review`, ten minutes for `implement`. |
| Hard cutoff | 1.2× the soft budget. |
| Depth | `depth` starts at zero; a call at trusted depth one or greater returns `refused: recursion-depth`. |

<a id="-model-effort-budget-and-depth"></a>

## 🎚️ Model, effort, budget, and depth

Model and effort selection:

- The caller's explicit model is passed to the target CLI; the bridge does not discover or validate model availability before dispatch.
- An omitted model uses the target host default and is represented as `host-default` in the envelope.
- The caller's explicit effort is normalized before dispatch.
  - Supported values are `minimal`, `low`, `medium`, `high`, `xhigh`, and `max`, with `trivial` and `none` accepted as aliases for `minimal`.
- An invalid value returns `blocked`; when a caller supplies supported-effort capabilities, one lower supported value may be recorded in `effort_substituted`.

Budget and result states:

| Item | Contract |
| -- | -- |
| Soft budget | Two minutes for `advise`, five minutes for `review`, and ten minutes for `implement`. A callee receives the budget in-band and is expected to scope its work to fit. |
| Hard cutoff | 1.2× the soft budget. |
| Transport input | Command-line calls reject task UTF-8 over 64 KiB or a constructed prompt over 68 KiB; MCP calls reject task UTF-8 over 16 KiB. A split or partition plan file is at most 1156 KiB as written, JSON escaping and whitespace included, and each split scope at most 64 KiB. All refuse before creating artifacts or launching a peer. |
| Timeout caps | Command-line `--timeout-seconds` is at most 1200 for `implement` and 350 for `advise` and `review`. MCP has its own caps (reverse timeouts). |
| Child output | Raw stdout records and every compacted record are bounded to 256 KiB, as is retained combined stdout/stderr. Overflow terminates the peer tree with `output-limit`. |
| `partial` | Valid work with explicit `remaining`. |
| `blocked` | Names the permission, authentication, or input blocker. |
| `timeout` | Identifies a cutoff. |
| `refused` | Identifies recursion protection or another deliberate refusal. |

Child output details:

- Codex commands keep only a UTF-8-safe 4 KiB prefix of completed output plus byte count and SHA-256 digest.
  - Prompts warn Codex to keep commands small without inline scripts or data and Claude to keep final JSON within the derived cap.
- Overflow still terminates the peer tree with `output-limit`, including final flush, timeout and cancellation paths.
  - Optional Codex-only `partial_output` salvages at most 4 KiB of the last complete agent message in the envelope and incident, labelled an unverified fragment for scoping follow-ups, never findings or a verdict.
- On Windows the full argv is measured with `list2cmdline` UTF-16 semantics; `.cmd`/`.bat` shims use a conservative 8,000-unit ceiling below Cmd.exe's 8,191-character limit.
  - The exact record-admission rules are in `docs/security.md`.

Depth and correlation:

- `depth` starts at zero for a caller-originated request.
- Before launching the peer, the transport increments it in `CC_CODEX_BRIDGE_DEPTH`.
  - The peer CLI and MCP process inherit that trusted value, and caller input cannot lower it.
- Negative depth is rejected, and a call received at trusted depth one or greater returns `refused: recursion-depth`.
- `run_id` is minted once at the outermost call and echoed through the call chain, so health records from both hosts can be correlated without conflating a Codex thread identifier with a Claude session identifier.

See also: [bridge_CC-Codex — set up the bridge](setup.md) · [bridge_CC-Codex — Claude Code](claude-code.md) · [bridge_CC-Codex — Codex](codex.md) · [bridge_CC-Codex — results and artifacts](results-and-artifacts.md)
