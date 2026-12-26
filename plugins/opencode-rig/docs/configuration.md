# OpenCode Rig — configuration

[📖 OpenCode Rig README](../README.md)

Every plugin option, its default and what it changes. Start with the defaults and change one option at a time when something does not fit your project.

| At a glance |  |
| -- | -- |
| Use when | You edit the plugin entry in `opencode.jsonc` |
| Related | [Install and CLI](install-and-cli.md) · [Git guardrails](git-guardrails.md) · [Delegation and agents](delegation-and-agents.md) |

______________________________________________________________________

## Configuration

Options live in the plugin entry of `opencode.jsonc`.

| Option | Default | Meaning |
| -- | -- | -- |
| `guardrails` | `"standard"` | `standard` guards dangerous commands and asks for Git forms outside its literal allowlist; `strict` classifies merge and cherry-pick as destructive; `off` disables escalation. |
| `artifacts` | `".opencode-rig"` | Artifact root inside the project. It may not escape the project directory. |
| `gates` | `[]` | Explicit gate commands. When set, detection is skipped. |
| `gateTimeoutMs` | `600000` | Per-gate timeout, between 1 second and 1 hour. |
| `maxParallel` | `4` | Ceiling for concurrent inline children, between 1 and 16. |
| `maxLoopRounds` | `3` | Round limit used to validate the `round-limit` stop reason, between 1 and 10. |
| `delegationRoster` | five models | Cheap-model roster; see [below](#delegationroster). |
| `ttlDays` | `30` | Age at which doctor reports a run as stale, between 1 and 3650. |
| `journal` | `true` | Append redacted tool-call records to the active run or artifact root. |
| `codemap` | `"auto"` | Codemap integration mode. `auto` is inert until a codemap provider is present. |
| `compactionPreserve` | `true` | Inject active run identity into compaction context. |
| `inspection` | `true` | Allow the hook to answer the role-agent shell ask for positively modelled read-only inspection and verification. A configured `deny` stays final; `guardrails: off` disables it. |
| `designedWrites` | `true` | Allow the narrow designed Git writes: the review fetch, a review worktree under the host temp root, and staging literal owned paths. A configured `deny` stays final. |
| `blueprint` | `true` | Allow a shipped command block, exact text or a shipped parameterized template whose named slots are literal values. `false` disables the allow. |
| `commandStyle` | `"recipe"` | How the shipped command contract reaches skill bodies and role cards; see [below](#commandstyle). |
| `execution` | `"fork-sandbox"` | A forked PR starts in the container. `all-sandbox` routes workflow verification through `rig_sandbox` and refuses host gate and script executions. `host` keeps the trust-only baseline. |
| `sandboxImage` | `""` | Digest-pinned container image for `rig_sandbox`. When empty, follow the receipt's `disposition` and `next_action`. |

Unknown option keys fail plugin setup instead of being ignored.

### `delegationRoster`

Cheap-model roster as `provider/model[#variant]`, at most five entries and user-adjustable.

The default is free-first:

- `opencode/hy4-flash-free`
- `opencode/deepseek-v4.1-flash-free`
- `opencode-go/deepseek-v4.1-flash` (the default paid model)
- `opencode-go/claude-haiku-5-5`
- `opencode-go/deepseek-v4-pro` (the stronger complex-task fallback)

The free models are zero-retention; avoid contributor endpoints that train on request data.

Task-fit routing picks one entry per delegated task; an empty array disables routing, so children inherit the parent model and an explicit model is refused.

### `commandStyle`

`recipe` injects the shipped command contract into skill bodies and role-card prompts:

- run the shipped literal forms,
- route ad-hoc code through `rig_script`,
- no `; echo "exit=$?"` tails or variable paths on designed writes,
- and chain worktree inspection with `&&`.

`composed` keeps the prior grammar-bounded instruction text. It grants no permission.
