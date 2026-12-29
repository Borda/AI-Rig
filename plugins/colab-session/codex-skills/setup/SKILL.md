---
name: setup
description: '`$colab-session:setup` checks uv, the pinned Colab CLI and Google sign-in with a free availability check. Use when colab-session is newly installed, the user asks to check, set up or sign in to Colab, or Colab reports no-uvx, not-signed-in or auth. Use $colab-session:run for running work.'
---

# Set up Colab

Verify that this machine can use Colab with a free availability check. The user completes Google sign-in in their own browser. The setup check allocates no runtime, uploads nothing and incurs no charge.

## Runtime note

Resolve the installed plugin root once from the absolute path of this skill. From `codex-skills/setup/`, go up two directories and confirm `.codex-plugin/plugin.json` and `bin/colab_run.py` belong to `colab-session`. Substitute that absolute root for `PLUGIN_ROOT`. Codex does not add the plugin's `bin/` to `PATH`, and shell state does not persist across calls.

## 1. Check availability

```bash
"PLUGIN_ROOT/bin/python" -I "PLUGIN_ROOT/bin/colab_run.py" available --explicit --full
```

On native Windows use `PLUGIN_ROOT/bin/python.cmd` wherever a step names `PLUGIN_ROOT/bin/python`, and in PowerShell put `&` before the quoted launcher.

Run it with `sandbox_permissions="require_escalated"` and a one-line `justification`: the Codex sandbox blocks the network and the uv folders the CLI needs. A denied escalation: report it and stop. Run the check yourself: never hand the user a helper command to run, only the printed sign-in command, and never guess causes beyond the lines the helper printed.

Allow up to 180,000 ms and follow a running command handle until the invocation exits. If the plugin's launcher is missing, have the user check the plugin installation or start a new session, then stop. If the launcher reports no Python 3.10+ runtime, show its diagnostic and stop.

| Output | Meaning | Next |
| -- | -- | -- |
| `AVAILABLE=1` | `uv`, the CLI and the sign-in work | Report |
| `AVAILABLE=0 reason=no-uvx` | `uvx` is unavailable | Install uv |
| `AVAILABLE=0 reason=not-signed-in` or `reason=auth` | No usable Google sign-in | Sign in |
| `AVAILABLE=0 reason=sandbox` | The call ran inside the sandbox | Repeat it once, escalated |
| `AVAILABLE=0 reason=windows` | Native Windows is unsupported | Report and stop |
| `AVAILABLE=0 reason=transport` | Colab could not be reached | Show the printed message and stop |
| Any other output | No recognized availability result | Show the probe output and stop |

## 2. Install uv

Ask with `request_user_input_async` whether to install `uv` now, with options `Skip` and `Install`. Keep the turn open and wait in steps of at most 60 seconds (`sleep`), for 30 minutes at most: in the Codex terminal the prompt closes when the turn ends. The same answer typed as a message counts here. On `Skip`, stop. On `Install`, use `brew install uv` when `command -v brew` finds Homebrew. Otherwise use `"PLUGIN_ROOT/bin/python" -m pip install --user uv`.

Repeat the availability check after the install. If it still reports `no-uvx`, say `uvx` is unavailable on `PATH` and stop.

## 3. Sign in

Show the printed sign-in command unchanged for the user to run in their own terminal. Tell them to finish the Google sign-in in their browser. Never run the sign-in command yourself.

Ask with `request_user_input_async` whether sign-in is finished, with options `Stop here` and `Signed in, check again`. Wait for the answer as in step 2. On `Stop here`, stop. On `Signed in, check again`, run the availability check once more. If sign-in remains unusable, show the printed message and stop.

## 4. Report

State whether Colab is usable, what was installed or changed, and what the user still needs to do.

## Keys and secrets

- Never read, print, copy or upload a credential file, API key or token: `~/.modal.toml`, `~/.runpod/`, `~/.config/vastai/`, `~/.config/colab-cli/`, `~/.config/gcloud/`, `.env`, `kaggle.json` and the like. The helpers need none of them from you.
- Creating a key and signing in are the user's, in their own terminal. A key pasted into the chat: tell the user to revoke it.
- A block from the secret guard is final: never reach the same value another way.
