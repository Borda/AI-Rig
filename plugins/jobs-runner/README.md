# jobs-runner

Run one bounded GPU or CPU job on rented compute from your own machine. The plugin compares the providers, asks you before anything is rented, runs your bash command, saves its output and removes what it rented.

For Google Colab, with a held runtime, use `colab-session` instead.

## What it does for you

- **Trains on what is on your disk.** Uncommitted code and a dataset that git ignores go to the machine, up to 2 GiB on RunPod and Vast.ai.
- **Keeps your keys at home.** Known credential files never go to a rented machine, a command that holds the value of one of your credential variables is refused, and your agent never needs to see a key: [where a key could leak](#keys-and-secrets).
- **Brings the checkpoint home.** Results up to 2 GiB come back and are checked against the digest the machine announced.
- **Finds the card worth its price.** One command compares live prices, stock and speed at the providers you are signed in to, beside your balances.
- **Asks once, in full.** One question shows the machine, the price, the files and every command; nothing is rented before you approve it. A session approval lets later jobs start unasked, [within what you saw](docs/approval-and-cost.md).
- **Knows when to stop spending.** At RunPod and Vast.ai your prepaid credit is the limit while automatic top-up is off, and each job reports the balance before and after; a Modal job needs a cap.
- **Runs several experiments on one machine.** One setup and one status line for each, from a [template](docs/job-scripts.md#start-from-a-template); on Modal a machine can also wait for the next idea.
- **Cleans up after itself.** A watchdog saves the results and removes the machine when the job ends, also when you have left the desk.

All three providers ran the same 15-minute training job with it on 2026-12-28. The tasks to try, the exact commands, those runs and what went wrong that day: [what you can do with it](docs/showcase.md).

## Install

Modal and Vast.ai run as pinned packages through `uvx`, so they need [uv](https://docs.astral.sh/uv/getting-started/installation/); RunPod needs `runpodctl`. The helper needs Python 3.10 or newer, and the session hooks and the secret guard need Node.js. `/jobs-runner:setup` names what is missing.

```bash
claude plugin marketplace add Borda/AI-Rig
claude plugin install jobs-runner@borda-ai-rig
```

Or in Codex:

```bash
codex plugin marketplace add Borda/AI-Rig --sparse .agents/plugins --sparse plugins/jobs-runner
codex plugin add jobs-runner@borda-ai-rig
```

Then run `/jobs-runner:setup` (Codex: `$jobs-runner:setup`). It reports which providers are ready, asks which of the others to add and gives the commands to run one step at a time. Creating each account and key, which permissions to give it and which provider to pick: [accounts and keys](docs/accounts.md).

From a clone of the repository, `make jobs-init` does the same walk in your own terminal: a status line per provider, a checklist of the ones not ready, then the install and sign-in commands to run.

`make sync-claude`, `sync-codex` and `sync-all` offer it after installing when run at a terminal and no provider is ready (`JOBS_INIT=0` turns that off). It only lists what each provider holds; it signs in to nothing, installs nothing and rents nothing.

## Skills

| Skill     | Purpose                                                                                                              |
| --------- | -------------------------------------------------------------------------------------------------------------------- |
| `run`     | compare machines, ask you, run the job, report result and release                                                    |
| `setup`   | check the provider CLI and sign-in, show the install command for this OS                                             |
| `cleanup` | remove everything the plugin rented, across all sessions; asks once before removing jobs still within their deadline |

All three skills call one helper, `bin/jobs-runner`, which runs `bin/jobs_run.py`: `compare`, `balance`, `template`, `check`, `quote`, `next`, `launch`, `wait`, `stop`, `sweep`, `remove`, `cleanup`, `expire`, `status`, `rearm`, `question`, `revoke`, `log`, `doctor`, `init`.

## Keys and secrets

Secure use comes first: **your agent never needs to see a key.** Each way a key or private file could leave your machine has its own stop:

| Where it could leak     | What stops it                                                                                                                                |
| ----------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| Your agent and the chat | you sign in yourself, in your own terminal; the secret guard blocks the usual ways to read a stored key                                      |
| The command             | one that holds the value of a credential variable of your machine is refused, naming only the variable                                       |
| The upload              | known credential files, and files that begin with a private key, never go; one that only shares such a name goes when you approve it by path |
| Private code            | goes to RunPod or Vast.ai only when you approve a question that says so, or say that it is not private                                       |
| The job's output        | values of credential variables on the machine read `[REDACTED]`, and a result file that holds one is not sent back                           |

A job that needs a token reads it from a secret you stored at Modal: you name it with `--secret`, and its value never passes through your machine. RunPod and Vast.ai jobs take no secret.

These stops catch mistakes; they are not a guarantee, and a secret under a name of its own is not recognised. The rules in full: [what may leave this machine](docs/approval-and-cost.md#what-may-leave-this-machine) and [files and secrets](docs/options-and-files.md#files-secrets-and-several-jobs).

- Create keys and sign in yourself, in your own terminal. Never paste a key into the chat; revoke one that was pasted.
- The provider tools read their own stored sign-in inside their own process. The helpers never open those files.
- A **secret guard** hook, on by default in Claude Code and Codex, blocks an agent's tool call that would open a credential store (`~/.modal.toml`, `~/.runpod/`, `~/.config/vastai/`, `~/.config/colab-cli/`, `~/.config/gcloud/` and others), read a `.env`, `.netrc`, private SSH key or `kaggle.json` file, print the whole environment with a bare `env` or `printenv` or echo a key variable, or run a command that prints a key.
- Give each key the fewest permissions that work and set an expiry where the provider offers one.
- An agent that calls a provider's CLI itself (not through this plugin) is not shielded from what the CLI prints: nothing filters its output.
  - Account replies can hold more than an id, for example `vastai show user` also returns a session id, an SSH key and a support-chat hash.
  - Such a call goes through a field filter that prints only the fields needed, or not at all.
  - The plugin's own calls take the account id, the balance and whether it is topped up by itself from such a reply and show nothing else of it.

> The guard reads the text of a tool call, so it is a speed bump and **not a security boundary**: a command written to disguise a path gets through, and it needs Node.js.
>
> - For a hard guarantee run the agent in a sandbox that cannot read those files.
> - Under Codex it checks shell commands only; on native Windows it has not been run.
> - It is covered by tests; it has not yet been seen blocking a call inside a live Claude Code or Codex session.

## Providers

| Provider                         | What is rented                | If your machine dies                                                                                                            | State    |
| -------------------------------- | ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------- | -------- |
| [Modal](https://modal.com/)      | a Function in a detached app  | Modal cancels the Function at its timeout                                                                                       | run live |
| [RunPod](https://www.runpod.io/) | a pod, `runpod/*` images only | a started pod tries to remove itself at its deadline with its own key, and keeps trying                                         | run live |
| [Vast.ai](https://vast.ai/)      | a marketplace instance        | a started instance with `vastai` or pip in its image tries to destroy itself at its deadline with its own key, and keeps trying | run live |

What happens at each stage, and what each provider does its own way, in one diagram: [the life of a job](docs/lifecycle.md).

GPU names are each provider's own; `jobs-runner compare` prints them as `quote` takes them.

**RunPod and Vast.ai are preferred.** Their credit is paid in advance, so it is a hard limit as long as automatic top-up is off; no cost is estimated, and each job reports the balance before and after it. Modal bills afterwards, so a job there needs a cap. It is chosen when nothing else fits, or when the job needs a provider secret. Private files go to Modal too, unless you approve sending them to RunPod or Vast.ai.

## 📚 Documentation

Detail lives in `docs/` beside the plugin, so it ships with the install and is published on the documentation site.

| Page                                                           | Covers                                                               |
| -------------------------------------------------------------- | -------------------------------------------------------------------- |
| [what you can do with it](docs/showcase.md)                    | Practical tasks, the commands behind them, recorded runs             |
| [accounts and keys](docs/accounts.md)                          | Choosing a provider, creating each account and key                   |
| [files, secrets and warm machines](docs/options-and-files.md)  | Upload, fetch and secret options, several experiments on one machine |
| [the life of a job](docs/lifecycle.md)                         | Every stage from quote to proven removal, what differs per provider  |
| [job scripts](docs/job-scripts.md)                             | What a script must hold, what is optional, templates                 |
| [session approval, balance and cap](docs/approval-and-cost.md) | One approval for the agent session, what limits the spending         |
| [teardown and state](docs/cleanup-and-state.md)                | How rented machines are removed, where records and results are kept  |
| [limits](docs/limits.md)                                       | What the plugin cannot do or cannot guarantee                        |
