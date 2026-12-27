# jobs-runner

Run one bounded GPU or CPU job on rented compute from your own machine. The plugin prices the job, asks you before anything is rented, runs your bash command, saves its output and removes what it rented.

For Google Colab, with a held runtime, use `colab-session` instead.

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
| `run`     | price a job, ask you, run it, report the result and the release                                                      |
| `setup`   | check the provider CLI and sign-in, show the install command for this OS                                             |
| `cleanup` | remove everything the plugin rented, across all sessions; asks once before removing jobs still within their deadline |

All three skills call one helper, `bin/jobs-runner`, which runs `bin/jobs_run.py`: `quote`, `next`, `launch`, `wait`, `stop`, `sweep`, `remove`, `cleanup`, `expire`, `status`, `rearm`, `question`, `revoke`, `log`, `doctor`, `init`.

## Keys and secrets

Secure use comes first: **your agent never needs to see a key.**

- Create keys and sign in yourself, in your own terminal. Never paste a key into the chat; revoke one that was pasted.
- The provider tools read their own stored sign-in inside their own process. The helpers never open those files.
- A **secret guard** hook, on by default in Claude Code and Codex, blocks an agent's tool call that would open a credential store (`~/.modal.toml`, `~/.runpod/`, `~/.config/vastai/`, `~/.config/colab-cli/`, `~/.config/gcloud/` and others), read a `.env`, `.netrc`, private SSH key or `kaggle.json` file, print the whole environment with a bare `env` or `printenv` or echo a key variable, or run a command that prints a key.
- Give each key the fewest permissions that work and set an expiry where the provider offers one.
- An agent that calls a provider's CLI itself (not through this plugin) is not shielded from what the CLI prints: nothing filters its output.
  - Account replies can hold more than an id, for example `vastai show user` also returns a session id, an SSH key and a support-chat hash.
  - Such a call goes through a field filter that prints only the fields needed, or not at all.
  - The plugin's own calls take the account id, and on RunPod the balance, from such a reply and show nothing else of it.

> The guard reads the text of a tool call, so it is a speed bump and **not a security boundary**: a command written to disguise a path gets through, and it needs Node.js.
>
> - For a hard guarantee run the agent in a sandbox that cannot read those files.
> - Under Codex it checks shell commands only; on native Windows it has not been run.
> - It is covered by tests; it has not yet been seen blocking a call inside a live Claude Code or Codex session.

## Providers

| Provider                         | What is rented                                | If your machine dies                                                                                                            | State    |
| -------------------------------- | --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- | -------- |
| [Modal](https://modal.com/)      | a Function in a detached app                  | Modal cancels the Function at its timeout                                                                                       | run live |
| [RunPod](https://www.runpod.io/) | a community cloud pod, `runpod/*` images only | a started pod tries to remove itself at its deadline with its own key, and keeps trying                                         | run live |
| [Vast.ai](https://vast.ai/)      | a marketplace instance                        | a started instance with `vastai` or pip in its image tries to destroy itself at its deadline with its own key, and keeps trying | run live |

GPU names are each provider's own: Modal `T4`, `L4`, `A10G`, `A100`, `A100-80GB`, `H100`; RunPod ids from `runpodctl gpu list --include-unavailable`; Vast names such as `RTX_4090`.

## 📚 Documentation

Detail lives in `docs/` beside the plugin, so it ships with the install and is published on the documentation site.

| Page                                                          | Covers                                                               |
| ------------------------------------------------------------- | -------------------------------------------------------------------- |
| [accounts and keys](docs/accounts.md)                         | Choosing a provider, creating each account and key                   |
| [files, secrets and warm machines](docs/options-and-files.md) | Upload, fetch and secret options, several experiments on one machine |
| [session approval and cost cap](docs/approval-and-cost.md)    | One approval for the agent session, what the cap counts              |
| [teardown and state](docs/cleanup-and-state.md)               | How rented machines are removed, where records and results are kept  |
| [limits](docs/limits.md)                                      | What the plugin cannot do or cannot guarantee                        |
