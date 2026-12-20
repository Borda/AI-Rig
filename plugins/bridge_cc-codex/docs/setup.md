# bridge_CC-Codex — set up the bridge

[📖 bridge_CC-Codex README](../README.md)

How to configure the bridge, what you approve along the way, and whether MCP is required. Setup is approval-bound on purpose, so you see the exact plan before anything changes.

<a id="-set-up-the-bridge"></a>

## 🧭 Set up the bridge

| At a glance |  |
| -- | -- |
| Invocation | `/bridge:setup` in Claude Code, `$bridge:setup` in Codex. |
| Defaults | `action=all target=peer scope=auto live=prompt`. |
| Produces | A setup result defined by `schemas/setup-result.schema.json`. |

The loaded host is the current host and `target=peer` resolves to the other integration.

> [!IMPORTANT]
>
> A current-host plugin, trust, authentication, and fresh session are external bootstrap prerequisites; a setup skill cannot repair the invocation surface from which it was loaded.

Once the plugin is loaded, the same command works on either host:

```text
/bridge:setup action=all target=peer scope=auto live=prompt
$bridge:setup action=all target=peer scope=auto live=prompt
```

These steps exist so every change is inspected and approved before it happens. Plain `/bridge:setup` and `$bridge:setup` invocations use those defaults. `all`:

1. Inspects, proposes, and reports every supported stage.
2. Asks for one expiring, one-use approval before safe configuration or repair, bound to the exact action, target, resolved scope, workspace, observed-state fingerprint, native argv, external capability, rollback record, and stop condition.

- Use `remaining` to decide which stages apply.
- Empty plans skip configuration approval.
- A disabled Codex installation still requires manual enablement.
- Check the 24-character approval reference in `limits` against the plan, then pass the full unchanged signed digest to `--approve` in your own terminal.

The plugin inventory check and approved configuration both run in the resolved workspace. A setup attempt can reclaim a stale mutation marker only while it holds the operating-system lock for that target and scope.

> [!WARNING]
>
> The digest is authenticated with a host-held per-user HMAC key so a caller cannot forge or alter a plan, but the digest is not consent: the operator or host permission surface must still approve the displayed operation.
>
> - A denial, changed digest, replay, failed probe, or failed operation stops without an equivalent retry.
> - An expired approval permits one replacement plan, new operations file, and fresh approval per stage; never reuse the old digest or approval, and stop on a second expiry.
>   - Recheck live-verification preconditions before planning its replacement.
> - The approval deadline is 300 seconds from plan issuance, not approval.
> - After an operator command, wait for the user to report completion before checking or advancing.

The remaining setup stages have distinct boundaries:

| Stage | Behavior and boundary |
| -- | -- |
| `action=check` | Credential-free inspection only. |
| `action=configure` and `action=repair` | Apply one approved native operation, then re-inspect the host inventory before reporting whether a fresh session is required. |
| `action=authenticate` | Launches only the peer's official no-capture login through a separately planned provider-owned interactive flow that the operator runs in their own terminal, outside model-captured tool streams, so Bridge can inherit the terminal without receiving login output. |
| `action=verify-live` | Performs one separately approved live probe through the same planner/executor; live verification uses a third action-bound approval for one paid provider call. |
| `live=skip` | Finishes at `inference-unverified`. |
| `live=required` | Is non-ready when the live approval or probe fails. |

One setup run owns one peer target. To prepare both integrations, complete the peer lifecycle from one host, honor any fresh-session boundary, then run the other host's setup skill; no approval or readiness claim is shared across them.

The setup result is defined by `schemas/setup-result.schema.json`, separate from the model bridge envelope:

- It reports the strongest evidence level reached: `static`, `host-authenticated`, `session-ready`, `workspace-ready`, or `live-verified`.
- It never treats process exit, authentication, or static checks as proof of inference.
- The deterministic setup CLI cannot prove the loaded session/workspace and therefore remains non-ready even after a successful point-in-time live probe.
  - The host skill may claim a stronger lifecycle result only after applicable loaded-session evidence is also present.
- The read-only MCP tool `bridge_status` returns these without calling a provider or writing state:
  - sanitized server identity, version, and schema/protocol version;
  - explicit binding status, binding identity, confirmed canonical workspace, and workspace fingerprint;
  - expected tool inventory.

<a id="-is-mcp-required"></a>

## 🔌 Is MCP required?

MCP is complementary to the bridge as a whole but mandatory for the Codex → Claude Code direction.

| Direction | MCP |
| -- | -- |
| **Claude Code → Codex** | Launches `codex exec` directly and does not need MCP. |
| **Codex → Claude Code** | Must use the packaged MCP server: a `claude --print` process started from a sandboxed Codex model turn cannot rely on the normal Claude authentication context, while the Codex host launches the MCP server outside that model sandbox. |

If you install only the Claude Code half to call Codex:

- MCP is not required, and the calls do not need the Codex plugin.
- `/bridge:setup` still reports a missing Codex plugin as pending configuration, proposes `codex plugin add bridge@borda-ai-rig --json`, and blocks its live verification until that plugin is installed and enabled.

If you install only the Codex half or want the complete bidirectional bridge:

- The `.codex-mcp.json` declaration and `bin/bridge_mcp.py` are required transport components, not optional enhancements.
- The MCP boundary provides the three request tools plus read-only status and native workspace binding tools and prevents model-controlled workspace, background, or session selection.

**Architecture — animated diagrams of both hosts and their own engines, MCP surface, setup lifecycle, permissions, workspace binding and the request lifecycle**

![Bridge architecture: Claude Code to Codex and Codex to Claude Code over one shared supervisor (animated)](../assets/images/bridge-architecture.svg)

The request lifecycle diagram follows one advise, review or implement call from entry through model, effort and budget selection, authority gates and peer launch to the result envelope, then covers the detached-job status, result and cancel controls and their terminal states.

![Bridge request lifecycle: entry, selection, gates, peer launch, result envelope and detached job states (animated)](../assets/images/bridge-request-arch.svg)

See also: [bridge_CC-Codex — Claude Code](claude-code.md) · [bridge_CC-Codex — Codex](codex.md) · [bridge_CC-Codex — model, effort, budget and depth](budgets.md) · [bridge_CC-Codex — results and artifacts](results-and-artifacts.md)
