# jobs-runner — session approval, balance and cap

[📖 jobs-runner README](../README.md)

Which files may go where, what one approval covers across an agent session, and what limits the spending.

## What may leave this machine

- **Private** means one of these: a secret, something you call private, or a project that is not proven public. Such files go to Modal. They go to RunPod or Vast.ai only when you approve a question that says so (`--allow-private`), or when you say that they are not private (`--not-private`). Secrets never go there.
- **Uncommitted, untracked or changed files of a public project are not private.** Add `--include-untracked` for files git does not track. Ignored files, such as a dataset, go only when you name them with `--data`, or a script with `--script`.
- **A separate repository inside a `--data` path** is judged by its own host, not by the project around it. So is one that holds a `--script` file, or that took the place of a folder the project tracks. A repository without a checkout (a bare or mirror clone) is never sent, like any `.git` folder. The question names as many repositories that are not proven public as it has room for; when it only counts some, `quote` prints all of them as `NOT_PROVEN=` lines.
- **Known credential files** such as `.env`, `*.pem`, `id_ed25519`, `kubeconfig`, `rclone.conf` or a Hugging Face `token` are never sent anywhere. Templates such as `.env.example` or `example.env` go. One of them refuses a folder named with `--upload`; `--data` and `--upload .` leave it out, and the question says so.
- **Files that show a private key** in their first 4 KB are never sent, whatever their name and whichever option names them, `--script` included. The opening line `-----BEGIN … PRIVATE KEY`, or that of a PuTTY key, is enough, so a test or a page with an example key stays here too. A folder leaves it out.
- **Files that only share a credential's name**, such as a translation `auth.json`, design `tokens.json`, `pip.conf`, `clearml.conf`, `terraform.tfvars` or `.aws/task-definition.json`, go when you name each one with `--allow-file`. The question shows each full path every time, and a session approval never covers them. In `.aws` and `.azure`, only `.yaml`, `.yml`, `.tf`, `.bicep`, `.bicepparam`, `.sh` and `.md` files and `.json` files for a task definition, policy, parameters, template or service can go, and none whose name speaks of a token, secret or credential or starts with `config`. In other hidden folders, such as `.kube` or `.codex`, nothing with such a name goes.
- A stage in the name, as in `secrets.prod.yaml`, `secrets-test.yaml` or `.envrc.local`, changes nothing. For `secrets` and `credentials` files these stages are known: prod, preprod, staging, dev, test, uat, sandbox, qa, ci, local, live and private. Any other secret under a name of its own is not recognised.

## One approval for the agent session

With `--session-usd TOTAL` on Modal, or `--session` on RunPod and Vast.ai, the approval question has a third answer, `Approve agent session`. Later jobs on that provider then start without a question. `Approve` keeps its meaning: the jobs of this question only.

- **What it covers:** any command, GPU and image, and further experiments on a warm machine that was rented under it, from the same agent session, checkout, provider and account. An upload path the question showed covers tracked files added or changed below it later. Files git does not track, ignored ones included, go without a question only as they were when you last approved them; credential-named files never.

- **What still asks:** private files sent to RunPod or Vast.ai (`--allow-private`), files named like a credential (`--allow-file`) and a `--script` git does not track, every time; an uploaded file git does not track, ignored or not, whenever it differs from the version you last approved and launched, also when that launch rented nothing, and such files with `--live-upload` always, unless the question that approved the session was for `--live-upload` too; files copied over SSH, or files of a project not proven public (`--not-private`), unless the question that approved the session said the same; a provider secret, an upload path, untracked files that the question did not show, another provider or account, and a job whose worst case is above what is left. A job whose own question you saw starts only when you approve that one: a no in your own words, or a dismissed question, is never overruled.

- **No total on RunPod and Vast.ai:** only the prepaid balance limits those jobs.

- **The total on Modal:** the jobs of the question count toward it, also those you launch after the approval ended.

  - A job counts with its worst case until its machine is proven gone, then with its time at the approved price plus 2% (at the rate the provider reported when a pod was removed for billing more).
  - A record that cannot be read, or a clock set back before the quote, leaves the total unknown, and you are asked.
  - What the cap does not count (see *Cost cap*) is not in the total either.

- **When it ends:** when the total is used, 24 hours after the quote, when the agent session ends, after `jobs-runner revoke` or a cleanup of everything, or when you are asked a newer question with a session total, whatever you answer to that one.

  - The jobs of its own question stay approved.
  - A session whose end no hook reports keeps its approval until the 24 hours are over: Codex on native Windows, a computer without Node.js, and a host that was killed. Run `jobs-runner revoke` there.

- **What you see:** `jobs-runner status` shows each one (`SESSION_APPROVAL=`), on Modal with its total and what is left. The agent names every command before it launches, on Modal with its worst case, elsewhere with the hourly price and the balance.

> You no longer see each command before it runs on the rented machine, where it can read the files and secrets you approved. A subagent shares the session id, so the plugin cannot tell it from the main conversation; the skills tell it to leave quoting and launching to the lead. No approval is stored: each launch reads your answer from the host's own record again, and only the end of one is kept.

## Prepaid balance: RunPod and Vast.ai

The balance is the limit, so nothing is estimated and `--cap-usd` is refused.

- The question shows the hourly price, the balance, the job timeout and up to 10 minutes to start before it. A balance that is used up or cannot be read stops the quote and the launch.
- A job that ended reports `BALANCE_BEFORE=`, `BALANCE_AFTER=` and `BALANCE_CHANGE=`, read from the provider; when another account is signed in by then, `BALANCE_AFTER=unknown` and no change. Other jobs on the account and charges booked later move the balance too, so the change is not the exact price of one job.
- `jobs-runner balance` shows every account at any time, and a `wait` shows the balance while a job runs.
- **Automatic top-up removes the limit.** Vast.ai reports it and the question then says so; a launch is refused when it was switched on, or can no longer be read, after the question that approved the job or its session. RunPod does not report it, so check it in its console.
- When the credit runs out the provider ends the machine, and results not brought back are lost.

## Cost cap: Modal

The cap bounds one approval: a new quote, for example when a research campaign resumes, asks again with its own cap.

- The quote reads the provider's current list price and refuses when the whole allowed life (timeout plus 10 minutes to start and 2 minutes for one removal try) of every covered launch together would cost more than `--cap-usd`. A removal that fails and is retried bills on top of that, and the question says so.
- A launch is refused when the price has risen more than 2% since the quote; the cap check counts that margin. This holds for every provider.
- RunPod's create call takes no price ceiling, so the rented pod's reported rate is read right after it: a pod billed above the margin is removed.
- The cap covers GPU time plus the 2 CPU cores and 8 GiB the Function is limited to, not image builds, storage or network traffic. A Vast.ai host may bill bandwidth in both directions, which only its balance shows.
- A RunPod or Vast.ai job rents a 20 GB disk, more when files go over SSH (about 2 GB above that, and more for more than 1 GB of files; the question shows it): Vast.ai offers are asked for priced with that disk, while RunPod's list price is for the GPU alone.
