---
name: setup
description: "Get this machine ready for the colab-session plugin: check uv and the pinned Colab CLI, check the Google sign-in, show the sign-in command, verify, and add the permission rule. TRIGGER when: user installed colab-session, asks to set up, sign in to or check Colab, or Colab reports no-uvx, not-signed-in or auth. SKIP: running work on Colab (use colab-session:run)."
argument-hint: '[--approve]'
allowed-tools: Bash(python -I *), Bash(command -v brew), Bash(brew install uv), Bash(python -m pip install --user uv), AskUserQuestion
effort: low
---

<objective>

Make Colab usable from this machine and prove it with one free check. Nothing is allocated, uploaded or billed.

NOT for: running work on Colab (`/colab-session:run`); signing in on the user's behalf, which opens Google in their browser and is theirs to do.

</objective>

<inputs>

- **No arguments**: interactive; asks before installing `uv`.
- **`--approve`**: non-interactive, used by `make sync-claude`. Ask nothing, install nothing, and report what the user still has to do.

</inputs>

<workflow>

## Step 1: Check

Any other `--<token>` than `--approve` → print `` ! Unknown flag(s): `--<token>`. Supported: `--approve`. `` and stop.

```bash
python -I "${CLAUDE_PLUGIN_ROOT}/bin/colab_run.py" available --explicit --full  # timeout: 180000
```

With `--approve`, record the probe result and go directly to Step 4 regardless of the probe output or exit status. The diagnostic and table below apply only to interactive setup.

`python: command not found` → tell the user to put Python 3.10+ on `PATH`, then stop. If the helper path is missing, tell the user to run `/reload-plugins` or start a new session, then stop.

| Output | Meaning | Next |
| -- | -- | -- |
| `AVAILABLE=1` | `uv`, the CLI and the sign-in work | Step 4 |
| `AVAILABLE=0 reason=no-uvx` | `uv` is not installed | Step 2 |
| `AVAILABLE=0 reason=not-signed-in` or `reason=auth` | no usable Google sign-in | Step 3 |
| `AVAILABLE=0 reason=windows` | native Windows is not supported | say so. Stop |
| `AVAILABLE=0 reason=transport` | Colab could not be reached | show the printed message. Stop |
| Any other output | No recognized availability result | Show the probe output and stop |

## Step 2: Install uv

Ask with `AskUserQuestion`, header `colab-setup`: install `uv` now? Options: `Skip` (the user installs it later) and `Install` (run the one command below). `Skip` → stop.

Run `brew install uv` when `command -v brew` finds Homebrew, otherwise `python -m pip install --user uv`. Then run Step 1 again. Still `no-uvx` → report that `uvx` is not on `PATH` and stop.

## Step 3: Sign in

Show the sign-in command the check printed, unchanged, and tell the user to run it in their own terminal and finish the Google sign-in in the browser. Never run it yourself.

Then ask with `AskUserQuestion`, header `colab-setup`: is the sign-in finished? Options: `Stop here` and `Signed in, check again`. On `Signed in, check again`, run Step 1 once more. Still not signed in → show the printed message and stop.

## Step 4: Permission rule

Run the block without asking: it adds `Bash(colab-session:*)` to `~/.claude/settings.json`, so helper calls stop prompting, and changes nothing when the rule is already there.

Permission rules do not change run approval. The main conversation asks the `colab-run` question as specified in `colab-session:run`. The helper checks for the answer before allocating, uploading or running.

```bash
python -I "${CLAUDE_PLUGIN_ROOT}/bin/merge_settings_permissions.py" --allow "${CLAUDE_PLUGIN_ROOT}/.claude-plugin/permissions-allow.json"  # timeout: 15000
```

Go to Step 5 after the block. If the merge fails, report its diagnostic.

## Step 5: Report

State in a few lines: whether Colab is usable, what was installed or changed, and what the user still has to do. A new permission rule applies from the next session.

## Keys and secrets

- Never read, print, copy or upload a credential file, API key or token: `~/.modal.toml`, `~/.runpod/`, `~/.config/vastai/`, `~/.config/colab-cli/`, `~/.config/gcloud/`, `.env`, `kaggle.json` and the like. The helpers need none of them from you.
- Creating a key and signing in are the user's, in their own terminal. A key pasted into the chat: tell the user to revoke it.
- A block from the secret guard is final: never reach the same value another way.

</workflow>
