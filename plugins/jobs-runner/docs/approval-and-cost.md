# jobs-runner — session approval and cost cap

[📖 jobs-runner README](../README.md)

What one approval covers across an agent session, and what the cost cap counts.

## One approval for the agent session

With `--session-usd TOTAL` the approval question has a third answer, `Approve agent session`. Later jobs on that provider then start without a question. `Approve` keeps its meaning: the jobs of this question only.

- **What it covers:** any command, GPU and image, and further experiments on a warm machine that was rented under it, from the same agent session, checkout, provider and account. An upload path the question showed covers files added below it later; ignored and credential-named files are never sent.

- **What still asks:** a provider secret, an upload path, untracked files or a script git does not track that the question did not show, another provider or account, and a job whose worst case is above what is left. A job whose own question you saw starts only when you approve that one: a no in your own words, or a dismissed question, is never overruled.

- **The total:** the jobs of the question count toward it, also those you launch after the approval ended.

  - A job counts with its worst case until its machine is proven gone, then with its time at the approved price plus 2% (at the rate the provider reported when a pod was removed for billing more).
  - A record that cannot be read, or a clock set back before the quote, leaves the total unknown, and you are asked.
  - What the cap does not count (see *Cost cap*) is not in the total either.

- **When it ends:** when the total is used, 24 hours after the quote, when the agent session ends, after `jobs-runner revoke` or a cleanup of everything, or when you are asked a newer question with a session total, whatever you answer to that one.

  - The jobs of its own question stay approved.
  - A session whose end no hook reports keeps its approval until the 24 hours are over: Codex on native Windows, a computer without Node.js, and a host that was killed. Run `jobs-runner revoke` there.

- **What you see:** `jobs-runner status` shows each one with its total and what is left (`SESSION_APPROVAL=`), and the agent names every command and its worst case before it launches.

> You no longer see each command before it runs on the rented machine, where it can read the files and secrets you approved. A subagent shares the session id, so the plugin cannot tell it from the main conversation; the skills tell it to leave quoting and launching to the lead. No approval is stored: each launch reads your answer from the host's own record again, and only the end of one is kept.

## Cost cap

The cap bounds one approval: a new quote, for example when a research campaign resumes, asks again with its own cap.

- The quote reads the provider's current list price and refuses when the whole allowed life (timeout plus 10 minutes to start and 2 minutes for one removal try) of every covered launch together would cost more than `--cap-usd`, or more than the RunPod balance. A removal that fails and is retried bills on top of that, and the question says so.
- A launch is refused when the price has risen more than 2% since the quote; the cap check counts that margin.
- A balance the provider does not report is not checked, and the question says so.
- RunPod's create call takes no price ceiling, so the rented pod's reported rate is read right after it: a pod billed above the margin is removed.
- The cap covers GPU time (Modal: plus the 2 CPU cores and 8 GiB the Function is limited to), not image builds, storage or network traffic (a marketplace host may bill bandwidth in both directions).
- A RunPod or Vast.ai job rents a 20 GB disk: Vast.ai offers are asked for priced with that disk, while RunPod's list price is for the GPU alone.
