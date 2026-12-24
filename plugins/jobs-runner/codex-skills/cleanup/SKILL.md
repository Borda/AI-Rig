---
name: cleanup
description: 'Find and remove rented machines jobs-runner left behind on Modal, RunPod and Vast.ai, and prove they are gone. TRIGGER when: user asks whether anything is still running or billing, asks to clean up or stop jobs-runner resources, a run ended RELEASE=unverified, or the session warning names open resources. SKIP: running a job (use jobs-runner:run); Colab runtimes (use colab-session:status).'
---

<objective>

Leave nothing of this plugin billing, and say plainly what could not be proven.

</objective>

<workflow>

Resolve the installed plugin root once from the absolute path of this skill: from `codex-skills/cleanup/`, go up two directories and confirm `.codex-plugin/plugin.json` and `bin/jobs_run.py` belong to `jobs-runner`. Codex does not add the plugin's `bin/` to `PATH`, and shell state does not persist across calls, so wherever a step says `jobs-runner <args>`, run this with that absolute root in place of `PLUGIN_ROOT`:

```bash
"PLUGIN_ROOT/bin/python" -I "PLUGIN_ROOT/bin/jobs_run.py" <args>
```

On native Windows use `PLUGIN_ROOT/bin/python.cmd` in that line, and in PowerShell put `&` before the quoted launcher.

Calls other than `status` need the network and folders outside the workspace: run them with `sandbox_permissions="require_escalated"` and a one-line `justification`. A denied escalation: say what could not be checked or removed, and stop.

Cleanup covers every jobs-runner resource of every session and every checkout that the signed-in provider account lists: the listings are account-wide. A Modal profile other than the active one is reached only through the open records.

1. `jobs-runner status` lists every open record of this user, from every project. A question about state only (`is anything still running?`): report those rows and their `WARN=` lines, say that asking the providers also removes what is past its deadline, and go on only when the user wants that or asks to clean up.
2. `jobs-runner sweep --all` removes what is past its deadline and prints what still runs. It needs no question.
3. No `RUNNING=` line: go to step 5.
4. `RUNNING=` lines may be another session's live work, so call `request_user_input_async`, listing each `RUNNING=` provider, name and deadline in the question title, options exactly `Remove all` then `Keep running`, and wait for the reply. Put at most 10 jobs in one question, so none is cut off, and ask again for the next 10. On `Remove all`, run `jobs-runner cleanup --only <name>`, repeating `--only` for each name that question listed: a job started since then is left and shows as `RUNNING=`. On `Keep running` or with no user to ask, remove nothing.
5. Report per provider: removed (`RELEASE=verified`), still running, foreign, unknown.
   - `NOT_LISTED=<name>`: nothing shows what became of the job, so it may still bill. It is unresolved: run `jobs-runner sweep --all` and report its result. `GONE=<name>`: this user has a record that the job was removed, and every provider with a client installed here was listed, under the account or profile signed in now, and none showed it. A `WARN=` beside it names providers with no client, which were not asked. A name with no record for this user, or one no listing could look for, is `NOT_LISTED=`: not clean.
   - `FOREIGN=`: machines this plugin did not create. Report the count and the check command; never remove them.
   - `SWEEP=unknown` or `RELEASE=unverified`: not clean. Show every `STOP_CMD=` and `CHECK_CMD=` line and say it may still bill.
   - `SWEEP=unclean`, or a `WARN=` that a machine now lists under another name or was rented under another account or scope: not clean. Show every `CHECK_CMD=` line and the warning; no stop command is offered for a machine this plugin did not name, so ask the user to check it in the provider's own tool or after signing in to that account, and say it may still bill.
   - `SWEEP=pending` with `PENDING=`: a create may still be in flight. Not clean; sweep again after a few minutes.
   - `WARN=unreadable record`: not clean; name the file.
   - `SWEEP=skipped`: that provider could not be listed and this machine has no record of a job there. Say it was not checked, never that it is clean.
   - Say "clean" only for a provider that printed `SWEEP=clean`, with no `RUNNING=` line left.

For a recurring check while a long job runs, the user can schedule the part that asks nothing: `jobs-runner sweep --all`, with the launcher above.

## Keys and secrets

- Never read, print, copy or upload a credential file, API key or token: `~/.modal.toml`, `~/.runpod/`, `~/.config/vastai/`, `~/.config/colab-cli/`, `~/.config/gcloud/`, `.env`, `kaggle.json` and the like. The helpers need none of them from you.
- Creating a key and signing in are the user's, in their own terminal. A key pasted into the chat: tell the user to revoke it.
- A block from the secret guard is final: never reach the same value another way.

</workflow>
