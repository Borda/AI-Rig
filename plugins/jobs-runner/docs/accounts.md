# Accounts, API keys and provider choice

[📖 jobs-runner README](../README.md)

How to create the key each provider needs, which permissions to give it, and how to hand it to the provider's command-line tool without it passing through your agent.

> **Never paste a key into the chat with your agent, and never write one into a file of your project.** Run every sign-in command below in your own terminal. A key that was pasted anywhere should be revoked and replaced.

The plugin's secret guard blocks agent tool calls that would open a stored key or a secrets file. It is a speed bump, not a security boundary: see [keys and secrets](../README.md#keys-and-secrets).

## Choose a provider

|  | [Modal](https://modal.com/) | [RunPod](https://www.runpod.io/) | [Vast.ai](https://vast.ai/) |
| -- | -- | -- | -- |
| What you rent | a function in a serverless app | a pod: community cloud, or secure cloud for a card only that one has and for files copied over SSH | a marketplace machine |
| Upload local files ([sizes](limits.md#sizes)) | code and small data | large data too | large data too |
| Private files | yes | only when you approve it | only when you approve it |
| Provider secrets | yes | no | no |
| What limits the spending | a cap per approval | the prepaid balance | the prepaid balance |
| Result files back | yes | yes | yes |
| Ends by itself if your machine is off | yes, at the function timeout | once the container has started, if the image has `gzip` | once the container has started, if the image has `gzip` and has or can install `vastai` |
| Container images; for files over SSH also an SSH server or `apt-get` | any | `runpod/*` only | any with `bash`, `gzip` and `pip` |
| Sign-in | browser | API key | API key |
| Price | list price, read at quote time | price of that cloud, read at quote time | changes by offer; the quote states a ceiling |

- Prefer **RunPod** and **Vast.ai**: their prepaid credit is a hard limit, as long as automatic top-up is off.
- Pick **Modal** for private files or a provider secret, and **RunPod** or **Vast.ai** for a large upload ([sizes](limits.md#sizes)).
- `jobs-runner compare` puts the machines that fit a task in order, with price, stock and balance. It rents nothing.
- A marketplace or community machine is somebody else's hardware: send it no private code or data you would not give that host.

Run every sign-in command in your own terminal, never through an agent's shell or Claude Code's `!` prefix: its output would enter the conversation.

## Modal

1. Create an account at [Modal](https://modal.com/). No key to choose permissions for.
2. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) if `uvx` is missing. In your own terminal run `uvx --exclude-newer 2026-12-20T00:00:00Z --from modal==1.7.1 modal setup` and finish the sign-in in the browser.
3. Set a workspace budget or spending limit in the Modal dashboard if your plan offers one.
4. Check: `/jobs-runner:setup modal` until it prints `AUTH=ok` and no `ACCOUNT=unreadable`.

Optional: create a secret in Modal for tokens your job needs, and name it with `--secret <name>`. Its value never passes through your machine.

## RunPod

1. Create an account at [RunPod](https://www.runpod.io/) and add a small prepaid balance with automatic top-up off. The balance is the spending limit; a quote is refused when it is used up or cannot be read.
2. In the console open the API key settings and create a key. Set an expiry date.
3. Give it only these permissions:

| Permission | Read | Write | Used for |
| -- | -- | -- | -- |
| Pods | yes | yes | create, list, read logs, delete |
| Catalog | yes | no | GPU list and prices |
| Account | yes | no | balance |
| Billing | yes | no | cost records, optional |

- Leave **All resources**, **Secrets**, **Authentication** and **Membership** off.
- A key with only these REST boxes was rejected by the tool's sign-in check with status 401; access in the **GraphQL API** section of the same form was needed too.

4. Install the tool: `/jobs-runner:setup runpod` shows the command for your system.
5. In your own terminal run `runpodctl doctor` and paste the key at its prompt.
   - It prints the key in clear text: do not copy its output anywhere.
   - Its SSH check fails on this key; the plugin does not need it, since it makes a key of its own for each job.
6. Check: `/jobs-runner:setup runpod` until it prints `AUTH=ok` and no `ACCOUNT=unreadable`; with that line the key lacks account read, and a quote is refused.

## Vast.ai

1. Create an account at [Vast.ai](https://vast.ai/) and add a small credit with automatic top-up off.
2. In the console create an API key with these permissions (**Standard** tab), following [Vast's permission categories](https://docs.vast.ai/api-reference/permissions.md):

| Row | Read | Write | Used for |
| -- | -- | -- | -- |
| Instances | yes | yes | create, list, read logs, destroy |
| Miscellaneous | enabled |  | search offers |
| User | yes | **no** | account information |
| Billing/Earning | no | no | the plugin reads no billing |

- **Leave User Write off:** it lets a key create further keys and change SSH keys.
- Leave the two-factor switches off; a command-line call cannot answer them.

3. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) if `uvx` is missing. In your own terminal run `uvx --exclude-newer 2026-12-20T00:00:00Z --from vastai==1.15.1 vastai set api-key` with nothing after it, and paste the key at the hidden prompt. Typing the key on the command line would leave it in your shell history.
4. Check: `/jobs-runner:setup vast` until it prints `AUTH=ok` and no `ACCOUNT=unreadable`; with that line the key lacks user read, and a quote is refused.

## When you stop using a provider

Revoke the key in the provider's console, then remove the stored copy: `~/.modal.toml`, `~/.runpod/config.toml` or `~/.config/vastai/vast_api_key`.
