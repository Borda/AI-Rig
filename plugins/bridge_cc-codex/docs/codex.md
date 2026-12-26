# bridge_CC-Codex — Codex

[📖 bridge_CC-Codex README](../README.md)

How to install the bridge for Codex and use it from Codex. The install is short; most of this page explains the workspace binding step, which fixes the project folder you confirmed before any call runs.

| At a glance |  |
| -- | -- |
| Install | `codex plugin add bridge@borda-ai-rig`, then `$bridge:setup` in a fresh Codex session. |
| Invocation | `$bridge:implement`, `$bridge:advise`, `$bridge:review`. |
| Transport | The bridge MCP server, declared in `.codex-mcp.json` and started by `bin/bridge_mcp.py`. |

<a id="-install-for-codex"></a>

## 📦 Install for Codex

Register the repository marketplace and add the Codex plugin:

```bash
codex plugin marketplace add Borda/AI-Rig
codex plugin add bridge@borda-ai-rig
```

The Codex manifest declares the bridge MCP server via `.codex-mcp.json`, which starts `bin/bridge_mcp.py`.

- Claude Code ships no `.mcp.json`: the Claude-to-Codex direction is CLI-only (`bin/bridge_call.py`).
- The plugin deliberately never ships that file because Claude Code would auto-discover it and register a server it has no use for.

If Codex asks you to trust or enable the installed MCP content, review the displayed command and approve it according to your local policy.

### Workspace binding

The server starts unbound; its launch directory locates installed code and never grants project authority.

1. Call `bridge_bind_workspace` with the known absolute project folder as untrusted `proposed_workspace`. Empty arguments retain manual selection followed by confirmation.
2. Confirm its exact canonical target in one native form, which states that Codex proposed the folder.
3. Every advise/review/implement call then requires the current `binding_id` returned by binding/status; missing or stale IDs fail before provider work.
   - Rebinding clears old authority immediately, including cancellation.
   - Folder resolution and directory identity are rechecked before each executable call.

Binding is process-local project identity, not editing approval, runtime permission, authentication, or paid-call consent.

Refused folders (`bridge_setup.py --workspace` refuses the same ones, with no marker rule, for every action except the read-only `check`):

- Filesystem root, home itself and every directory above it, and installed payload/cache folders.
- Agent configuration homes with everything inside them (`~/.claude`, `~/.codex`, and the directories `CLAUDE_CONFIG_DIR` and `CODEX_HOME` name).
- User credential directories with everything inside them (`~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.kube`, `~/.docker`).
- Outside Windows, `/etc` with everything inside it.

Project subdirectories of home are allowed. `bridge_implement` additionally needs project evidence in the bound folder or an ancestor below the home; advise and review need none. Accepted evidence:

- `.git` (directory or worktree file), `.hg` or `.svn`.
- `pyproject.toml`, `setup.py` or `setup.cfg`.
- `package.json`, `Cargo.toml` or `go.mod`.
- `pom.xml`, `build.gradle` or `build.gradle.kts`.
- `CMakeLists.txt` or `Makefile`.

Start a fresh Codex session after installation, then run the Codex-side setup skill:

```text
$bridge:setup
```

The Codex half degrades cleanly when `claude` is absent or unauthenticated: setup reports the prerequisite and bridge calls return a structured blocked result.

> [!NOTE]
>
> The static planner does not establish that the current MCP session is loaded or workspace-bound; use `bridge_status` from a fresh Codex session for that evidence. The bridge does not install Claude, read credentials from files, or fall back to a shell call inside the Codex sandbox.

<a id="how-codex-asks-questions"></a>

### How Codex asks questions

Codex questions use a [short shared guide](../rules/codex-user-questions.md) shipped locally by this plugin.

- The root uses a permitted question route with meaningful presets and built-in custom input; children hand decisions back to the root.
- Host restrictions still apply; this does not override a plain-text-only host.

Codex asks only for a genuinely missing decision, material input or protected action. Authorized preparation, internal recovery and completion need no new consent. Existing answers, scope/digest confirmation and runtime permission remain authoritative. Recovery guidance is self-contained in this package; it does not require Codex Rig to be installed.

- **Order of controls:** Codex prefers permitted synchronous input, then this plugin's packaged native terminal form (`ask_user`, served by `bin/user_questions_mcp.py`).
  - Each plugin ships its own provider; no sibling installation or user-settings change is required.
- **The local form** waits for the answer and binds it to the decision ID and frozen scope digest.
  - Closed choices use a selectable list; open-ended indexes, ranges, severity combinations and exact-token confirmations use native text input with the complete grammar.
  - It performs no commands, repository writes, credential reads, network access or permission changes.
- **Approve/Deny replies** bind to one unchanged, unambiguous conversational decision without demanding its displayed key again. Ambiguity, supersession, exact-token/digest and runtime-permission rules remain enforced.
- **No consent by default:** no answer, cancellation or unsupported input grants consent.
- **Plain text:** when required, all context, reports, confidence and limitations come before the question.
  - The question and complete options or accepted input syntax are the final terminal block, with no trailing summary or status.
  - Headless hosts retain an explicit unresolved-input fallback.
- **Dismissed question:** a user-reported dismissed question leaves its decision pending.
  - The root checks another suitable control, then asks once in its final plain-chat response if no control remains usable.
  - The dismissed transport stays unsuitable for later required questions in that host until delivery is verified again.
  - Rejected question calls resume at the pending decision without replaying delivered report context.
- **Existing code-review evidence:** the owning workflow handles new requests or explicit resume without a routine reuse/fresh prompt, preserving validated output and revision limits.
- Claude-specific question behavior is unchanged.

<a id="-use-from-codex"></a>

## ⚡ Use from Codex

Use the Codex skills for the same three operations:

```text
$bridge:implement --model <claude-model> --effort <effort> --timeout-seconds 600 "Implement the bounded change and report the files touched."
$bridge:advise --model <claude-model> --effort <effort> --timeout-seconds 120 "Explain the smallest safe next step without editing files."
$bridge:review --model <claude-model> --effort <effort> --timeout-seconds 300 "Review the current diff and list actionable findings."
```

The skills invoke the bridge MCP tools `bridge_implement`, `bridge_advise`, `bridge_review`, `bridge_status`, and `bridge_bind_workspace`.

Malformed UTF-8 and oversized JSONL frames produce errors for those frames. The server can then handle the next request. An invalid `timeout_seconds` value produces a parameter error before launch.

| Tool group | Contract |
| -- | -- |
| Bridge request tools | Accept `task`, optional `model` and `effort`, and optional `timeout_seconds`, `depth`, `run_id`, and supported-effort capability data. Omitted model, effort, depth, and run ID use the host-default, `medium`, zero, and a new UUID respectively. |
| `bridge_bind_workspace` | Accepts optional untrusted `proposed_workspace`; user confirms the exact canonical project in one native form. The call itself raises that form and sends nothing to a provider, so it runs before any confirmation exists; call it alone. Empty arguments retain manual selection and confirmation. Rebinding clears old authority; no form support means unbound. |
| `bridge_status` | Accepts no workspace override and performs no peer, provider, write, repair, or authentication operation. |
| Reverse timeouts | Implementations accept at most 700 seconds; advice and review accept at most 350 seconds because their one allowed timeout retry, including per-attempt termination and drain overhead, must also finish within the MCP host's 900-second deadline. |
| Host boundary | The server requires native user-confirmed project binding and the current binding ID, and rejects model-supplied workspace, background, and session fields. |

The bridge supplies the budget preamble, invokes `claude -p` with the narrowest permission mode for the verb, and returns the same compact envelope used by the Claude half.

- The peer's bounded verbose `details` remain in the transcript referenced by the envelope; they are not copied into the caller's context.

> [!WARNING]
>
> Do not invoke `claude -p` directly from a sandboxed Codex model turn: the bridge MCP server is the supported transport because it runs in the host context where the normal Claude authentication path is available.

See also: [bridge_CC-Codex — set up the bridge](setup.md) · [bridge_CC-Codex — Claude Code](claude-code.md) · [bridge_CC-Codex — model, effort, budget and depth](budgets.md) · [bridge_CC-Codex — results and artifacts](results-and-artifacts.md)
