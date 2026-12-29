# colab-session

Some tasks need a real CUDA GPU or a TPU that your machine does not have. This plugin runs them on Google Colab from your own machine, without a browser. It checks that Colab is usable, asks you before anything is billed, uploads the code, runs the job, downloads the result and reports the release verdict.

Runs in: [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins) [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference)

## What it does for you

- **Keeps your keys at home.** The plugin itself reads and sends none, refuses a command in which it recognises one and an include with a credential file, and your agent never needs to see a key: [where a key could leak](#keys-and-secrets).
- **Runs your notebook as it is.** A whole `.ipynb` runs until done within the minutes you approved, `%pip`, `!cmd` and plots included, and [comes back executed](#run-a-notebook), also after a failing cell.
- **Brings the weights home.** A file you name comes back whole, up to 2 GiB; what travels in parts is checked against its digest.
- **Survives an interruption.** After a lost connection, a lapsed sign-in or a full local disk, the same call goes on where it ended while approved minutes are left.
- **Asks once, then stays within it.** One question shows the hardware, the commands, the upload and the limits. A session approval covers later runs too, and all of them share [one total](#what-you-approve).
- **Ends only what it started.** A release counts as verified when Colab's own list no longer shows the runtime, and one whose owner cannot be proven is never stopped automatically.
- **Steps in when your machine has no accelerator.** A task that needs CUDA or a TPU gets a Colab proposal by itself, and every spawned agent knows how to hand such work back.

The tasks to try, what stays on your machine and two recorded runs: [what you can do with it](docs/showcase.md).

## Install

```bash
claude plugin marketplace add Borda/AI-Rig
claude plugin install colab-session@borda-ai-rig
```

Or in Codex:

```bash
codex plugin marketplace add Borda/AI-Rig --sparse .agents/plugins --sparse plugins/colab-session
codex plugin add colab-session@borda-ai-rig
```

Then run `/colab-session:setup` (Codex: `$colab-session:setup`) once per machine. It checks the pieces below, tells you what is missing and adds the Claude Code permission rule, so you don't have to hunt for them. If you prefer to do it by hand:

1. Install `uv` (for example `brew install uv`).
2. For OAuth sign-in, run `uvx --exclude-newer 2026-12-06T00:00:00Z --from google-colab-cli==0.8.1 colab sessions` once in a terminal and complete the Google sign-in.
3. For application default credentials, set `COLAB_AUTH=adc` for the plugin. In a terminal, run `uvx --exclude-newer 2026-12-06T00:00:00Z --from google-colab-cli==0.8.1 colab --auth adc sessions`, follow the printed `gcloud` step, then run `uvx --exclude-newer 2026-12-06T00:00:00Z --from google-colab-cli==0.8.1 colab --auth adc usage` to confirm ADC.

`COLAB_AUTO=off` disables the automatic trigger. Setup and explicit Colab requests still check readiness with `available --explicit`.

A free account works as best effort; paid units unlock larger GPUs. Linux and macOS are supported; native Windows is refused.

A good first try is small: run setup, then ask for one short test on a `T4`. Keep what helps and change what doesn't.

## Check what you hold

Not sure what you are still holding? Run `/colab-session:status` in Claude Code or `$colab-session:status` in Codex to see the signed-in account's sessions, hardware, compute-unit balance and hourly rate.

- The report lists this checkout's records separately, so you can see an unresolved allocation even if Colab lists no active sessions.
- It shows available stop commands without running them and leaves the records unchanged.

Runway estimates how long a positive balance will last at the current rate. A matching checkout record adds the runtime's age, run name and state file. In this example with fictional values, the runtime has no local record.

```text
Colab status

 ┌────────────┬─────────┬────────┬───────────┬───────────┐
 │ Balance    │ Rate    │ Runway │ Active    │ Held here │
 ├────────────┼─────────┼────────┼───────────┼───────────┤
 │ 8.00 units │ 0.16 /h │ ≈ 50 h │ 1 runtime │ 0 records │
 └────────────┴─────────┴────────┴───────────┴───────────┘

 ┌─────────┬───────┬──────────┬─────────┬─────┬───────────────────┐
 │ Session │ Accel │ Shape    │ Variant │ Age │ Owner             │
 ├─────────┼───────┼──────────┼─────────┼─────┼───────────────────┤
 │ demo    │ L4    │ Standard │ GPU     │     │ not recorded here │
 └─────────┴───────┴──────────┴─────────┴─────┴───────────────────┘
 demo
   endpoint  gpu-l4-s-ep1
```

## Use

![One run: detect, request, get approval, run the batch and verify release](assets/images/run-arch.svg)

Ask for what you need ("run this test on a Colab T4"), or invoke `/colab-session:run`. The skill also applies on its own when a task needs a CUDA GPU or TPU and the machine has none. Apple MPS and ROCm do not count as CUDA.

You can also ask for a CPU runtime (`cpu`) or the High-RAM machine shape (`cpu+highram`, `T4+highram`, `G4+highram`, `H100+highram` or `A100+highram`; it needs Colab Pro or Pro+, and L4 and TPUs offer one shape only). Those are used only when you ask: a task that merely lacks a local GPU never goes to a CPU runtime, and a High-RAM runtime that Colab lists with the Standard shape is released before anything is uploaded.

When Colab is not usable, you get the reason and numbered steps to enable it, and the task continues locally or stops.

It announces itself: the main conversation sees the skill, and every spawned agent gets a short note on how to hand GPU work back. No other plugin needs to mention it. `COLAB_AUTO=off` turns the note off.

### Run a notebook

Ask for it ("run this notebook on Colab"). The notebook runs as it is, in a Jupyter kernel on the runtime: `%pip`, `!cmd`, `%%bash` and plots work, and a failing cell stops it, as with **Run all** in the browser.

- **Time:** it runs until done, within the runtime minutes you approve. Commands keep their limit of 480 s each; notebooks have none of their own.
- **Result:** the executed notebook comes back to `.temp/colab/<run>/logs/<job>/colab-executed/`, also after a failing cell, a time limit or a lost connection. Each call while it runs saves the copy so far in a `partial` folder beside it. Plots and images stay in it up to 100 MB in all; above that the largest outputs are replaced by a note.
- **Other files:** what the notebook writes is gone when the runtime is released, except the files the run was told to fetch, such as trained weights: whole up to 2 GiB each. A large file can take several calls, which go on where the last one ended, and the runtime bills meanwhile.
- **Interruptions:** a lost connection, a sign-in that lapsed or a full local disk does not end the run while approved minutes are left. The runtime waits, and bills, until you fixed it and the call is repeated. The last download may run a few minutes past the approved time, so that a finished result is not thrown away. Two rare cases differ: when the approval in the session transcript cannot be read, the runtime is released, since nothing then says how long it may bill; and when the sign-in lapses while the notebook is being sent, it can take up to 7 billed minutes until the helper sees that nothing started and releases the runtime.
- **Keys:** the plugin sends no secrets. A cell that reads a key with `userdata.get("NAME")` or `os.environ["NAME"]` stops with an error at once. `os.environ.get("NAME")` gives `None` instead, and the cell goes on without the key.
- **Not possible without a browser:** mounting Drive, uploading a file by hand, `auth.authenticate_user` and anything else that waits for the browser fail at that cell.
- **Full disk:** a cell that fills the runtime's disk fails like any other cell and is named with its error. Its own output may be missing from the copy, and the line then says so.

### One approved run

Here is what happens once you approve a standalone run. `batch`:

1. allocates the runtime
2. uploads the approved snapshot
3. runs any approved setup and the job
4. downloads listed outputs
5. attempts any release it owes

If the helper returns `NEXT=retry`, the skill repeats the same call to resume the existing job.

### Holding, locking and release

Before allocating, the skill outlines the runs it intends to make.

- With two or more, it asks to keep the runtime and holds it for those runs, because Colab may refuse a new one or leave the request pending.
- It releases after the last planned run, and earlier only when the hardware is very expensive (`A100`, `H100`, `G4`) and the next run is tens of minutes or hours away.
- A possible later need does not hold a runtime, and a kept runtime bills while idle.

Only one gated call works on a run at a time (`request`, `up`, `sync`, `setup`, `job`, `fetch` and `batch`). A second call answers `LOCKED=1` with `HOLDER=`, a deadline for remote jobs or uploads, and `CHECK_CMD=` for checking assignments. The skill retries its own batch job until its deadline.

Three `LOCKED=1` replies in a row naming other holders, including another batch, end retries, whether they name the same holder or different ones; only a reply without `LOCKED=1` resets the count.

The skill skips `down`, reports release as unverified, and shows the check command and the call to retry in a session.

Gated calls bind one state file to the run.

- A second file gets `REFUSED=state-file`, and trying to change the run of an existing state file gets `REFUSED=state-run`.
- Rebinding requires the old file, active entries for the run, and its lease to be absent.
- While the bound file exists, `down` from another file reports its holdings and available stop or check commands without stopping them.

The helper sends any stop it owes even if a local write or result download fails.

- It then reports `WARN=` for failed writes and `UNSAVED=job:<id>` when a job's result or logs could not be saved.
- A stop still goes out when the helper cannot read its lease, state file or run binding, and release is then reported as unverified.
- If the terminal batch cursor cannot be saved, the helper reports the outcome and any release verdict, exits nonzero, and gives `NEXT=report-and-stop`.
- A saved terminal cursor lets an interrupted release resume without rerunning the job.

`batch` refuses before allocating when an output path is invalid or the approved setup command is missing.

- For `SETUP=needed`, the skill names the rerun with the approved setup command.
- For `SNAPSHOT_MISMATCH=`, it names the same batch call.
- The skill renews approval at most once per gated step.
- Agent handoffs and manual runs can use the separate subcommands.
- The `hardware` subcommand lists supported GPU and TPU names offline.

The `research` plugin also uses it: `/research:run --colab` and the program key `accelerator` measure on Colab. Without this plugin, local and Docker runs work and a Colab request stops with the install command.

## What you approve

In Codex the question is asked with `request_user_input_async` and the answer is read from the thread's own record.

- A spawned thread cannot approve.
- Answer in the prompt itself. In the Codex terminal it closes when the agent's turn ends, and an `Approve` typed as an ordinary message does not count; the agent then asks again.
- Codex skills run the calls that reach Colab outside the sandbox, which blocks the network and the uv folders; an availability check left inside it reports `reason=sandbox`, and another call that cannot reach Colab there adds `SANDBOX=1`.
- The note to spawned agents and the permission rule are Claude Code only.

Nothing is uploaded or billed until the main conversation asks one `colab-run` question, built from a request file by a fixed template, and you answer `Approve once`, `Approve agent session` or `Decline`. Codex offers `Approve` and `Decline` only.

- The request binds the exact job command, any setup command, every include and whether uncommitted changes may be uploaded.
- The question also shows each approved command whole; `request` is refused when they do not fit, and `request-<n>-lists.json` holds the same text.
- The question shows the hardware, balance and rate, file count and bytes, tracked files whose names look secret, granted scopes, the runtime policy, and whether Colab was requested or chosen automatically.
- Every call that allocates, uploads or runs re-renders the question and looks for your exact answer in the session transcript.

A changed scope, a reached limit or a resume needs a new answer, unless an earlier `Approve agent session` covers it: later requests under any run name, for the same repository and hardware and with limits no larger, are approved without a question while all of them together stay within the limits you approved.

- The total holds what every runtime under the approval used, and the whole limits of each one that is not released yet. A run that asked for the full limits therefore leaves no room for another run name until its runtime is released.
- The total is kept in the allocation records under `.temp/colab/registry/`, so deleting a run's folder or state file does not change it. Deleting the folder of the run whose question you approved ends the approval. When a record there cannot be read, you are asked again and the message names the file; `Approve once` works without it, unless it is this run's own record or names no run.
- With several session approvals, the newest one caps everything after it. A request that only an older one covers needs room in both.
- A runtime that already works under the approval is not stopped because another run took room; its own limits and your `Decline` still end it. With a unit limit, runs side by side count each other's units, so another run's work can bring a run to its limit sooner.
- Units count from the balance read at the release. A runtime that ended without such a reading, or whose use a refill hides, counts with its whole unit limit.
- An approval given to an earlier version of the plugin still covers its own run name only.
- Commands and tracked files with ordinary names may differ.
- You are asked again when a request holds one of these and the grant did not: an upload of uncommitted changes, an include, a program scope entry, or a tracked file whose name looks secret.
- A later `Decline` to the granting question revokes it. A `Decline` to a question of another run makes that run name ask again, until you approve one of its questions or give a newer session approval.
- A grant whose question named one commit (`--commit`) covers that commit only; one for committed files also covers later commits.
- Codex has no session grant.

On Claude Code, a damaged transcript line that still shows part of a question or an answer ends every approval before it, because it may hold a newer answer; you are then asked again. Other damaged lines change nothing.

When spend cannot be read (an unreadable registry record or folder), the limit counts as reached and no new request is written: fix or remove the path the message names, and the current approval applies again.

> **This is discipline, not a security boundary.**
>
> - The helper finds the transcript through the session id and Claude config home, which the calling command can set.
> - An approval has no age limit within its session, one answer covers every gated call of its scope, and it binds paths and limits, not file content.
> - It stops the shipped workflow and a model lapse from spending or uploading without an answer.
> - A command deliberately built to forge the transcript, or to call the CLI without the helper, is not stopped.

Executed code and output are logged under `~/.config/colab-cli/history/` on your machine.

## Keys and secrets

Secure use comes first: **your agent never needs to see a key.** Each way a key could leave your machine has its own stop:

| Where a key could leak  | What stops it                                                                                                      |
| ----------------------- | ------------------------------------------------------------------------------------------------------------------ |
| Your agent and the chat | you sign in yourself, in your own terminal; the secret guard blocks the usual ways to read a stored key            |
| The command             | one in which a key is recognised is refused before anything is written                                             |
| The upload              | an include that is or holds a credential file is refused; the question names tracked files whose names look secret |
| The runtime             | the plugin hands it no key, and `userdata.get` in a notebook fails at once                                         |

> [!NOTE]
>
> Tried live on 2026-12-30 on a Colab CPU runtime: a made-up key stood in three variables of the helper's environment and in a file Git ignores. It turned up in no process environment and in none of the 34,575 files searched on the runtime, nor in any file the plugin wrote here. The Colab CLI's own history folder was not searched.

These stops catch mistakes; they are not a guarantee. What they do in detail, and what passes them:

- Create keys and sign in yourself, in your own terminal. Never paste a key into the chat; revoke one that was pasted.
- The plugin reads, stores and sends no key. The Google Colab CLI alone holds your Google sign-in, and the helper never opens its files.
- An include that is or holds a credential file is refused: env files, private keys, names such as `credentials.json` or `id_rsa`, and key stores of providers. Templates such as `.env.example` pass. A file under such a name that holds no secret is sent once it is committed, also when its folder is an include. Files Git tracks go as committed there too, and a `WARN=` line names those you edited since. The settings of a repository inside an included folder (`.git`, `.hg`, a bare clone) stay here.
- A command that holds a key is refused before anything is written, also when your shell put the key there from a variable. The helper compares the command with the variables of your shell that are named like a credential and never shows or stores their values.
- Both rules look at names and common forms, so they catch a mistake but prove nothing: a key under an ordinary name passes, and so does a token or API key made only of letters or only of digits with fewer than 32 characters. A password or secret of six characters or more is refused whatever it looks like. A file Git tracks is uploaded whatever its name, and the approval question names the tracked files whose names look secret.
- A **secret guard** hook, on by default in Claude Code and Codex, blocks an agent's tool call that would open a credential store (`~/.modal.toml`, `~/.runpod/`, `~/.config/vastai/`, `~/.config/colab-cli/`, `~/.config/gcloud/` and others), read a `.env`, `.netrc`, private SSH key or `kaggle.json` file, dump the environment or echo a key variable, or run a command that prints a key.
- Give each key the fewest permissions that work and set an expiry where the provider offers one.

> The guard reads the text of a tool call, so it is a speed bump and **not a security boundary**: a command written to disguise a path gets through, and it needs Node.js. For a hard guarantee run the agent in a sandbox that cannot read those files. Under Codex it checks shell commands only; on native Windows it has not been run. It is covered by tests; it has not yet been seen blocking a call inside a live Claude Code or Codex session.
>
> A secrets file is looked for where the shell would find it: after a plain `cd`, and through an unquoted `*`, `?` or `[...]` pattern. A command too long, or naming too many files, to check within the host's hook time limit is refused.
>
> Not followed: a path held in a variable other than `HOME` or printed by another command, `pushd`, `cd` with an option or inside `{` or `if`, `{a,b}` lists, `**` below one level, a path opened by code inside a script, and a copy of a whole folder that holds a store.

## Runtimes and cost

- Each allocation attempt has a name no other holder can carry, the run name, a counter and a random token (`airig-<run>-<n>-x<6 hex digits>`), and a record under `.temp/colab/registry/` before it is requested.
  - Stopping or adopting a runtime by that name can therefore never reach another checkout's runtime or an earlier attempt's.
  - A name an older version wrote without a token is never stopped by name, only by the endpoint its record holds.
- The helper verifies stops against a server listing.
  - The release verdict covers the whole run, even when `down --name` or hung-job cleanup stops only one allocation.
  - An active registry entry for the run keeps release unverified, and `down --name` prints the stop command for a known runtime it leaves running.
  - The skill follows `NEXT=` and shows the printed stop or check commands if release remains unverified.
- Every visible `.json` entry under `.temp/colab/registry/` means release is unproven, even if its contents say `closed`.
  - The helper moves a record to `registry/closed/` when it proves release or the user dismisses every open candidate.
  - A record whose allocating account was never recorded, or changed while it was allocated, is settled only by a listing that names its runtime and reads the signed-in account; its `WARN=` line asks you to check each account and, only when neither shows the runtime, to run `orphans --dismiss <name>`. That closes the record with its allocation time still counted against the approved runtime minutes. The dismissal is refused while the helper's own listing still shows the runtime. A name that matches no allocation applies to every run.
  - An unreadable state file or registry keeps release unverified, and the helper still attempts stops it can authorize.
  - For `REGISTRY_SKIPPED=registry/`, restore access and rerun. Keep the directory in place.
  - For an unreadable named entry, run the printed check command and stop this run's assignments before removing it by hand.
  - Remove only an entry named for this exact run (`airig-<run>-<number>` with an optional `-x` suffix of exactly six lowercase hex digits before `.json`) or one whose name matches no allocation. Leave other runs' entries in place.
- A runtime whose owner cannot be proven is reported with its stop command and never stopped automatically. All runtimes are never stopped at once.
- A device is not guaranteed and allocation can take minutes. After a capacity refusal the plugin waits and retries up to 10 minutes by default. It never swaps to other hardware on its own.
- A warning at the end of a turn reports active registry entries and shows stop commands for known endpoints, once per session for each change in what it reports.
  - It appears at the end of a turn and not when you quit, because neither Claude Code nor Codex shows what a session-end hook prints. A runtime that a turn cut short left behind is named at the end of the first turn of your next session in that checkout.
  - It appears once per session for each change in what it reports (an allocation, an endpoint, a candidate's state, or whether the check was complete), so a runtime left after an earlier warning, or an attempt that later records its runtime, is still named with its stop command, and it never blocks or continues the turn.
  - Unreadable entries are named with the check command.
  - The hook never stops a runtime.
  - It uses the helper's pinned CLI from `bin/_colab/cli-pin.json`.
  - With `COLAB_AUTH=adc`, the helper and hook put `--auth adc` right after `colab` in stop and check commands.
  - If the warning reaches its time budget, it reports an incomplete check.
- Codex asks you to trust the plugin's hooks before they run.
  - Without Node.js the hooks cannot run, and both hosts say so at session start.
  - The Codex turn-end warning and start message were checked against the hook output schemas in the Codex 0.175.0 binary, not in a live Codex session.

## Known limitations

This plugin is young, so here is what is and is not proven yet.

Platforms and testing:

- Native Windows is refused.
- Live runs covered only macOS under Claude Code: a `T4` before the last changes to locking, release and stopping, and a CPU runtime on 2026-12-30 with the current code (a notebook, 20 MB of weights, a second run under the same session approval, both releases verified).
- A full `/research:run --colab` campaign, TPU and Linux have not been run live.
- The warning hook was run against a held runtime and, with a test entry, by a real Claude Code turn, but not by a real Codex turn.
- The approval check is not a security boundary; see [What you approve](#what-you-approve).
- Capacity varies by account and by time. High-end types (`A100`, `H100`, `G4`) may be refused for as long as you retry.
  - `up` waits and retries clean capacity refusals within `--wait-minutes` and prints `REFUSED_IN_ROW=<n> hw=<types> since=<UTC time>` when it gives up.
  - Each refused attempt keeps its `cause` in its registry entry (`capacity` may clear later; `entitlement` and `too-many` do not clear by waiting).
- The `rate` in the approval question is the account's burn rate when `preflight` ran (non-zero while any runtime is held), not the price of the requested hardware. A balance read more than 10 minutes before the request is shown with its age.
- `units_spent` is the drop of the account's compute-unit balance between readings, so runs that overlap in time each count the other's spend. The release keeps a closing reading, also when it could not be verified.

Release and records:

- `down` run while another call is active can stop a runtime without being able to update its record; the line then says `records=kept`. Run `down` again after the other call ends to confirm the release.
- For a state file that does not exist, `down` in this plugin refuses, while Research without the plugin answers `RELEASE=none-held`.
- Nothing cleans up `.temp/colab/`, so records, logs and results accumulate. Once a run's release is verified and you no longer need its results, you can delete `.temp/colab/<run>/` by hand. Keep `.temp/colab/registry/`, including `closed/`: it records what each run held and for how long.
- Foundry versions before 0.90.3 delete files under `.temp/colab/` after 30 days, including the records of runtimes still held.

Edge cases found by reading the code, with no test that reproduces them:

- On Claude Code, an earlier `Approve once` or `Approve agent session` answer is still accepted while the same question has been asked again and not yet answered.
- A balance reading that `preflight` takes before a new approval request, but saves after it, counts toward that request's unit limit.
- A checkout whose folder name ends in whitespace is read under the wrong path.

## Areas for improvement

- Confirm a release in one `down` call, even while another call is active.
- Give the same answer for a missing state file with and without this plugin.
- Fix the three edge cases above and cover each with a test.
- Add a command that removes the records and results of released runs.
- Run live on the current code: a `T4`, a TPU, a full Research campaign, Linux and a real Codex turn.

## What is inside

| Part                            | Purpose                                                                                             |
| ------------------------------- | --------------------------------------------------------------------------------------------------- |
| `claude-skills/run/SKILL.md`    | the protocol: detect, ask, allocate, run, release                                                   |
| `claude-skills/setup/SKILL.md`  | check the machine, guide the sign-in, add the permission rule                                       |
| `claude-skills/status/SKILL.md` | report account usage, sessions and checkout records without changing them                           |
| `codex-skills/`                 | the same three skills for Codex                                                                     |
| `codex-skills/status/SKILL.md`  | check the account and checkout through the Codex launcher                                           |
| `bin/colab_run.py`              | the only caller of the pinned [`google-colab-cli`](https://github.com/googlecolab/google-colab-cli) |
| `bin/_colab/`                   | the helper's code, one module per concern; `colab_run.py` is the entry point                        |
| `bin/_colab/cli-pin.json`       | the pinned CLI command and endpoint pattern, shared by the helper and the turn-end warning          |
| `bin/codex_approval.py`         | reads your answer from a Codex thread's record                                                      |
| `bin/colab_vm_runner.py`        | runs on the Colab VM: executes jobs, writes the result                                              |
| `hooks/colab-orphans.js`        | turn-end warning about runtimes still assigned, once per change in what it reports                  |
| `hooks/colab-announce.js`       | tells each spawned agent how to reach Colab                                                         |
| `references/perf-profiling.md`  | handoff between a spawned agent and its lead                                                        |
| `references/gpu-tests.md`       | choosing and reporting a repository's GPU tests                                                     |
