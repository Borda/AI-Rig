# Codex Rig — network access and command preapproval

[📖 Codex Rig README](../README.md)

GitHub read access through the `github-read` profile and workflow command preapproval. Git approval and commit handoffs stay in the README. Nothing here widens access on its own: you opt in, and you can stop at any step.

## Network access and GitHub reads

| At a glance |  |
| -- | -- |
| Profile | `github-read`, opt-in per session |
| Reader | `shared/github_read.py`, the sole GitHub data transport |
| Fallback | Limited public metadata, confidence capped at `0.89` |

> [!IMPORTANT]
>
> Codex Rig never enables persistent unrestricted workspace network access.

- **Profiles:**

  | Profile | Network | `.git` writes under workspace roots | Selection |
  | -- | -- | -- | -- |
  | `github-read` (extends `:workspace`) | GitHub-domain requests through the network proxy | Permitted | Opt-in |
  | `local-workflow` | Disabled | Permitted | Selected by this checkout |

  Neither enforces HTTP methods or executable identity, and stricter host restrictions stay in force.

- **Where each is defined:**

  - This checkout defines `github-read` in project `.codex/config.toml` without selecting it.
  - Explicit setup or repository sync installs the managed Codex-home profile for other projects, preserving explicit defaults and adding `default_permissions = "local-workflow"` when no default exists.
  - Direct plugin installation alone does not install it.

- **Opt in** for a fresh session with `codex -c 'default_permissions="github-read"'`.

- **Reader:** `shared/github_read.py` is the sole GitHub data transport. It prefers authenticated `gh` but never reads credentials, and permits only audited view groups, REST GET, and GraphQL query operations.

- **Approval:** sufficient active grants run directly; missing capability uses runtime approval for the complete reader or collector.

  - A generic permission error does not prove a host denial.
  - Explicit denial, server authorization rejection, or continued failure after approval remains a diagnostic stop; the workflow never enables a profile or repairs credentials automatically.
  - If approval is denied, the current tool call stops; send a new message to continue.

- **Public fallback:** limited metadata fallback applies only to network, auth, rate-limit, or timeout failures, caps confidence at `0.89`, and lists omitted evidence.

- **Job logs:** use the same reader with `gh api /repos/OWNER/REPO/actions/jobs/JOB_ID/logs`; it retries once with `--allow-escape-sequences` and sanitizes terminal controls. This flag is restricted to job-log GETs.

- **`classic-token-forbidden`:** an organization policy rejects classic personal access tokens; configure an organization-permitted credential before retrying. Runtime approval cannot override that policy.

- **Other paths:** Kaggle, marketplace refresh, and paid live calibration retain their own runtime approval paths. See [Reusable GitHub approval](../shared/native-skill-contract.md#reusable-github-approval).

### Questions

Codex questions prefer permitted synchronous input, then this plugin's packaged native terminal form (`ask_user`), described in the [shared question guide](../shared/codex-user-questions.md).

When remediation may need a scope or commit choice, its selection command identifies the packaged form to discover before using async or chat fallback.

- The form waits for the answer, binds it to the decision ID and frozen scope digest, and performs no commands, repository writes, credential reads, network access or permission changes.
- No answer, cancellation or unsupported input grants consent.
- Codex asks only for a genuinely missing decision, material input or protected action; authorized preparation and internal recovery need no new consent.
- Headless hosts retain an explicit unresolved-input fallback.

## Workflow command preapproval

| At a glance |  |
| -- | -- |
| Setting | Native `approvals_reviewer = "auto_review"` plus `[auto_review].extra_policy` |
| Applied by | Repository session-policy sync, root `make sync-codex` |
| Covers | User-invoked skills and flows of three plugins |

Repository session-policy sync selects native `approvals_reviewer = "auto_review"` and adds the scoped workflow policy through `[auto_review].extra_policy`.

- It supplements the existing approval policy and never replaces a user-owned `[auto_review].policy`.
- It covers user-invoked skills and flows of the `codex-rig@borda-ai-rig`, `codemap-py@borda-ai-rig`, and `bridge@borda-ai-rig` plugins.
- It checks the complete command and nested checks rather than granting a blanket interpreter or gate-runner prefix.
- It also covers executable code blocks, inline helpers, verified path/argument substitutions, required dependency environments, configured gates, and already-authorized local commits.
- Existing sandbox grants still run directly without review.

> [!WARNING]
>
> This is automatic approval handling, not a deterministic guarantee that every command will execute.
>
> - Managed restrictions, actual denials, protected data, out-of-scope operations, and missing action-specific authorization remain effective.
> - If automatic review rejects a command, report its actual reason; do not call it missing user consent or route around it.
> - Source policy tests do not establish live reviewer decisions or installed UI behavior.
> - Direct plugin installation does not install repository session policy; root `make sync-codex` projects it, and a new session is required.

See also: [Codex Rig — roles and routing](roles-and-routing.md) · [Codex Rig — quality gates and artifacts](quality-gates.md) · [Codex Rig — PR review to remediation](pr-review.md) · [Codex Rig — operations](operations.md) · [Codex Rig — design notes and package reference](reference.md)
