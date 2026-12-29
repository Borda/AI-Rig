---
name: setup
description: 'Get this machine ready for the jobs-runner plugin: check the provider CLI and sign-in, show the install command for this OS, and ask before installing. TRIGGER when: user installed jobs-runner, asks to set up or sign in to Modal, RunPod or Vast.ai, or jobs-runner reports a missing CLI or sign-in. SKIP: running a job (use jobs-runner:run).'
---

<objective>

Make one provider usable without ever seeing its API key.

</objective>

<workflow>

Resolve the installed plugin root once from the absolute path of this skill: from `codex-skills/setup/`, go up two directories and confirm `.codex-plugin/plugin.json` and `bin/jobs_run.py` belong to `jobs-runner`. Codex does not add the plugin's `bin/` to `PATH`, and shell state does not persist across calls, so wherever a step says `jobs-runner <args>`, run this with that absolute root in place of `PLUGIN_ROOT`:

```bash
"PLUGIN_ROOT/bin/python" -I "PLUGIN_ROOT/bin/jobs_run.py" <args>
```

On native Windows use `PLUGIN_ROOT/bin/python.cmd` in that line, and in PowerShell put `&` before the quoted launcher.

Calls other than `status` need the network and folders outside the workspace: run them with `sandbox_permissions="require_escalated"` and a one-line `justification`. A denied escalation: say what could not be checked or removed, and stop.

1. Run `jobs-runner init --status`: one `PROVIDER=<name> STATE=<state>` line each; `ready` needs no setup. A `WARN=` about Node.js: tell the user first, since the secret guard is off without it. When the user named no provider:
   - Call `request_user_input_async` once; the question itself lists each provider that is not `ready` with its state and what it rents (`PLUGIN_ROOT/docs/accounts.md` §Choose a provider) and asks which to set up, more than one allowed. None chosen: stop.
   - Every provider `ready`: say so and stop, unless the user asks to change one.
   - Take the chosen providers one at a time through steps 2-6, each step naming the exact command the user runs.
   - Read `PLUGIN_ROOT/docs/accounts.md`: show §Choose a provider when the user is choosing, and before a sign-in the provider's numbered steps with its permission table, unchanged.
2. Run `jobs-runner doctor <provider>`. It prints `INSTALL_ROUTE=`, `INSTALL_CMD=`, `INSTALL_DOCS=` and `AUTH=`.
3. `INSTALL_ROUTE=none` with no CLI present: give the user the `INSTALL_DOCS=` link (`MISSING=uv` means uv is what to install) and stop. Never guess an install command and never pipe a downloaded script into a shell.
4. `INSTALL_CMD=` not empty: ask the user with that exact command inside the question text, and run it only on a yes.
5. `AUTH=ok` already: go to step 6, which also checks the account. Otherwise sign-in is the user's to run in their own terminal: show the `SIGNIN_CMD=` line. Never through `!` or any shell of this session: what such a command prints, the key included, enters the conversation. Never ask for a key in chat and never write one into a file.
   - `runpodctl doctor` prints the typed key in clear text: tell the user not to paste its output anywhere. Its ssh check may fail on a key without authentication scope; the plugin does not need it: it makes its own key for each job. `WARN=ssh not found` from `doctor`: large files need OpenSSH on this machine.
   - A RunPod key needs pod read and write, catalog and account read, and access in the GraphQL API section.
6. Verify with `jobs-runner doctor <provider>`. Not `AUTH=ok` after two tries: report the `reason=` and stop. `ACCOUNT=unreadable` after `AUTH=ok`: the account could not be read, so no quote can pass. Run `doctor` once more; if it repeats, the key most likely lacks account read (RunPod) or user read (Vast.ai) permission: show that permission row of the table and stop.
7. Advise a small prepaid balance on RunPod and Vast.ai with automatic top-up off, and a workspace spend limit on Modal: it is the last bound if every other control fails. `jobs-runner balance` shows what each account holds and warns when Vast.ai may charge again; RunPod does not report that, so the user checks it in the console.

## Keys and secrets

- Never read, print, copy or upload a credential file, API key or token: `~/.modal.toml`, `~/.runpod/`, `~/.config/vastai/`, `~/.config/colab-cli/`, `~/.config/gcloud/`, `.env`, `kaggle.json` and the like. The helpers need none of them from you. A provider CLI's account reply can hold more than an id (a session id, an SSH key), so never run one unfiltered: pipe it through a filter that prints only the fields you need.
- Creating a key and signing in are the user's, in their own terminal. A key pasted into the chat: tell the user to revoke it.
- A block from the secret guard is final: never reach the same value another way.

</workflow>
