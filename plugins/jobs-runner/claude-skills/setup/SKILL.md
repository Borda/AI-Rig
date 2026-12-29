---
name: setup
description: 'Get this machine ready for the jobs-runner plugin: check the provider CLI and sign-in, show the install command for this OS, and ask before installing. TRIGGER when: user installed jobs-runner, asks to set up or sign in to Modal, RunPod or Vast.ai, or jobs-runner reports a missing CLI or sign-in. SKIP: running a job (use jobs-runner:run).'
argument-hint: '[<provider>] [--approve]'
allowed-tools: Read, Bash, AskUserQuestion
effort: low
---

<objective>

Make one provider usable without ever seeing its API key.

</objective>

<inputs>

- **No arguments, or a provider name** (`modal`, `runpod`, `vast`): interactive; asks before installing anything or adding a permission rule.
- **`--approve`**: non-interactive, used by `make sync-claude`. Ask nothing, install nothing, sign in to nothing: only add the permission rules and report.

</inputs>

<workflow>

Any other `--<token>` than `--approve` → print `` ! Unknown flag(s): `--<token>`. Supported: `--approve`. `` and stop.

## With `--approve`

Do these three things and stop; the numbered steps below are for interactive setup only.

- Run `jobs-runner init --status` and keep its output. Continue whatever it prints or returns.
- Add both rule lists in one write; it also removes the exact deny rules an earlier version shipped in a form that blocked nothing (`permissions-deny-retired.json`):

```bash
python -I "${CLAUDE_PLUGIN_ROOT}/bin/merge_settings_permissions.py" --allow "${CLAUDE_PLUGIN_ROOT}/.claude-plugin/permissions-allow.json" --deny "${CLAUDE_PLUGIN_ROOT}/.claude-plugin/permissions-deny.json" --retire-deny-file "${CLAUDE_PLUGIN_ROOT}/.claude-plugin/permissions-deny-retired.json"  # timeout: 15000
```

- Report in a few lines: each provider's state, a `WARN=` line unchanged, how many allow and deny rules were added and how many deny rules were retired, and `/jobs-runner:setup <provider>` for a provider that is not `ready`. A failed merge: show its message, and never create the settings file. The rules are user-wide and stay after the plugin is removed; renting still needs the approval question of `jobs-runner:run`.

## Interactive setup

1. Run `jobs-runner init --status`: one `PROVIDER=<name> STATE=<state>` line each; `ready` needs no setup. A `WARN=` about Node.js: tell the user first, since the secret guard is off without it. When the user named no provider:
   - Call `AskUserQuestion` once, `multiSelect` true, as a checklist of the providers that are not `ready`. Each option's description carries its state and, from `cat "${CLAUDE_PLUGIN_ROOT}/docs/accounts.md"` §Choose a provider, what it rents and how sign-in works. None chosen: stop. A single provider not ready: ask yes or no about it.
   - Every provider `ready`: say so and stop, unless the user asks to change one.
   - Take the chosen providers one at a time through steps 2-6, each step naming the exact command the user runs.
   - Before a sign-in, show that file's numbered steps for the provider, with its permission table, unchanged: account, key, permissions, sign-in.
2. Run `jobs-runner doctor <provider>`. It prints `INSTALL_ROUTE=`, `INSTALL_CMD=`, `INSTALL_DOCS=` and `AUTH=`.
3. `INSTALL_ROUTE=none` with no CLI present: give the user the `INSTALL_DOCS=` link (`MISSING=uv` means uv is what to install) and stop. Never guess an install command and never pipe a downloaded script into a shell.
4. `INSTALL_CMD=` not empty: ask the user with that exact command inside the question text, and run it only on a yes.
5. `AUTH=ok` already: go to step 6, which also checks the account. Otherwise sign-in is the user's to run in their own terminal: show the `SIGNIN_CMD=` line. Never through `!` or any shell of this session: what such a command prints, the key included, enters the conversation. Never ask for a key in chat and never write one into a file.
   - `runpodctl doctor` prints the typed key in clear text: tell the user not to paste its output anywhere. Its ssh check may fail on a key without authentication scope; the plugin does not need it: it makes its own key for each job. `WARN=ssh not found` from `doctor`: large files need OpenSSH on this machine.
   - A RunPod key needs pod read and write, catalog and account read, and access in the GraphQL API section.
6. Verify with `jobs-runner doctor <provider>`. Not `AUTH=ok` after two tries: report the `reason=` and stop. `ACCOUNT=unreadable` after `AUTH=ok`: the account could not be read, so no quote can pass. Run `doctor` once more; if it repeats, the key most likely lacks account read (RunPod) or user read (Vast.ai) permission: show that permission row of the table and stop.
7. Permission rules are user-wide and stay after the plugin is removed, so ask once before adding any, naming both lists in the question. Allow rules: every helper subcommand except `cleanup`, which can stop any session's machine in bulk and so keeps its prompt (`stop` and `remove` only remove, never rent). Deny rules: no `modal run|deploy|shell`, `runpodctl pod create` or `runpodctl create`, or `vastai create instance` around the plugin, also through `uvx`; and no reading of `~/.modal.toml`, `~/.runpod/`, `~/.config/vastai/`, `~/.vast_api_key`, `~/.config/colab-cli/`, `~/.config/gcloud/`, any `.env` or any `kaggle.json`. Listing and stopping stay allowed.
8. Add only what the user agreed to: allow with `python -I "${CLAUDE_PLUGIN_ROOT}/bin/merge_settings_permissions.py" --allow "${CLAUDE_PLUGIN_ROOT}/.claude-plugin/permissions-allow.json"`, deny with the same helper and `--deny "${CLAUDE_PLUGIN_ROOT}/.claude-plugin/permissions-deny.json" --retire-deny-file "${CLAUDE_PLUGIN_ROOT}/.claude-plugin/permissions-deny-retired.json"`, which also removes the exact broken deny rules an earlier version added. If the helper says the settings file is not found, ask the user whether to create it with `{}`, and on a yes create it and run the helper again.
9. Advise a small prepaid balance on RunPod and Vast.ai with automatic top-up off, and a workspace spend limit on Modal: it is the last bound if every other control fails. `jobs-runner balance` shows what each account holds and warns when Vast.ai may charge again; RunPod does not report that, so the user checks it in the console.

## Keys and secrets

- Never read, print, copy or upload a credential file, API key or token: `~/.modal.toml`, `~/.runpod/`, `~/.config/vastai/`, `~/.config/colab-cli/`, `~/.config/gcloud/`, `.env`, `kaggle.json` and the like. The helpers need none of them from you. A provider CLI's account reply can hold more than an id (a session id, an SSH key), so never run one unfiltered: pipe it through a filter that prints only the fields you need.
- Creating a key and signing in are the user's, in their own terminal. A key pasted into the chat: tell the user to revoke it.
- A block from the secret guard is final: never reach the same value another way.

</workflow>
