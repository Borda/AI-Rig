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

## Files, secrets and several jobs

| Option                | What it does                                                                      | Providers |
| --------------------- | --------------------------------------------------------------------------------- | --------- |
| `--upload PATH`       | copies the files git tracks under `PATH` into the job's directory                 | Modal     |
| `--live-upload`       | packs those paths again at every launch, under the same approval                  | Modal     |
| `--include-untracked` | also sends files not yet added to git; the question names them at quote time      | Modal     |
| `--fetch PATH`        | brings the job's files back to `.temp/jobs-runner/results/<job>/` of the checkout | all       |
| `--secret NAME`       | lets the job read a secret you stored at the provider                             | Modal     |
| `--runs N`            | one approval covers N launches, their worst cases added up against the cap        | all       |
| `--session-usd TOTAL` | also offers to approve the agent session on this provider, up to that total       | all       |
| `--idle-stop SECONDS` | ends a job early once no agent has waited on it for that long (600 or more)       | all       |
| `--keep-warm SECONDS` | after each experiment, keeps the machine that long for a further one              | Modal     |

- `/research:run --compute=jobs` (requires `research` plugin) measures a research campaign this way.
- A live upload sends what git lists at each launch, so a file created after the quote goes too, unnamed in the question; use a frozen upload (no `--live-upload`) when that matters; the research route always uploads live, because the code changes between its measurements.
- `--script` files are sent whole whatever git says about them; the question says when git does not track one.
- A whole-checkout upload (`--upload .`) also leaves out `.temp/`, `.cache/`, `.experiments/`, `.reports/`, `.claude/` and `.codex/`.
- Ignored files are never uploaded by `--upload`; a `--script` file is read from the checkout whatever git says about it.
  - Credential-named files (`.env`, `*.pem`, `kaggle.json`, provider key stores and the like) never go even when tracked: a path naming one is refused, a whole-checkout upload leaves it out and the question says so, as it does for links, submodules and names with control characters.
  - An upload is at most 20 MiB and is frozen at quote time; it is refused (`REFUSED=git`) when git cannot list the files' modes.
- The approval question is at most 1,500 characters and holds every command whole, so that you see all of what you approve.
  - A command or a list of untracked files that does not fit is refused when quoting: put long steps in a script file of the checkout, upload it (`--upload`, Modal) or fetch it from a pushed ref inside the command (RunPod, Vast.ai; the question shows the command that fetches it, never the fetched text), and run it with a short command; `--script` sends its text whole, so it does not shorten the question.
  - A command or script that holds the value (6 characters or more) of a credential variable of this machine is refused with `REFUSED=secret-in-command`, naming only the variable.
  - Tracked file names are listed as far as room allows, always with their count, size and digest.
  - Every value in the question is shown as what it is: only printable ASCII appears as it is; a backslash, a tab, a newline and every other character appear as an escape such as `\\`, `\t` or `\u2028`, a run of more than two spaces inside a line shows its rest as `\x20` (indentation of up to 8 is kept), and every list item is in double quotes.
- Results travel through the job's output as one archive of at most 1 MiB gzipped (384 KiB on Vast.ai; the answer names the limit it met), checked against its digest and kept as `results/<job>.tgz`.
  - Only files inside the `--fetch` paths are written.
  - A file outside them, a link, a path leaving the result folder, a name this system cannot write, and a name an agent host loads as instructions (`CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, `AGENTS.override.md`, `GEMINI.md`, anything in `.claude/`, `.codex/` or `.agents/`), even when asked for, is left in the archive and named.
  - Never unpack the archive into a checkout: that undoes this rule.
- Inside the machine, the value of every environment variable named like a credential is replaced with `[REDACTED]` in the job's output, and a result file holding one is not sent back; `AIRIG_SECRETS` is the exception, as it holds only the names of the Modal secrets asked for.
  - A value of several lines counts whole and line by line, from 6 characters up.
  - A name counts when it holds `TOKEN`, `SECRET`, `PASSWORD`, `PASSWD`, `API_KEY`, `ACCESS_KEY`, `PRIVATE_KEY`, `CREDENTIAL`, `AUTH` (not `AUTHOR` or `AUTHORITY`), `COOKIE`, `DSN` or `WEBHOOK`, or ends in `_KEY`, `_PAT`, `_PASS` or `_PWD`.
  - **A secret stored under any other name, or shorter than 6 characters, passes.**
  - This covers the job's own output, not the provider's build or system logs, and not a value the job rewrites (for example base64).

## How nothing gets left behind

![jobs-runner run: quote, approval, launch gates, wait, teardown and release proof, with every refusal and end that affects spend (animated)](assets/images/run-arch.svg)

1. **Deadline in the name.** Each resource is named `airig-<deadline>-<random>`, so it can be judged expired even with no local record.
2. **Record before create.** The name is written to the state folder (below) before the provider is asked to create anything.
3. **Teardown on every exit**, including Ctrl-C and termination signals: stop, then list again. `RELEASE=verified` only when the listing no longer shows it; a failed listing is unknown, never clean, and so is a failed stop of a resource too new for the listing to show.
4. **Gate before every launch.** Expired `airig-` resources of that provider are removed first; if that cannot be proven, nothing is rented. A listing row that cannot be read (no usable id, or a name that is not text) does not stop the removal of the machines that can, but that provider is never called clean: `WARN=` counts such rows, a job not found beside them keeps its record, and new launches there are refused until the listing reads in full.
5. **Session end.** A hook removes what that agent session rented and still has open, from whichever project it launched, in a background process logged to `cleanup.log` in the state folder.
   - Session start removes, the same way, the records already past their deadline and names the rest.
   - Ending a session only starts that removal as a background attempt (it does not run without Node.js, nor on Codex for native Windows), so run `status` before closing the machine; a job it misses is removed by its deadline or by `cleanup`.
   - A `stop`, `remove`, `cleanup` or session end is recorded before any provider call, so a launch still creating that machine removes it once it exists.
6. **Local watchdog.** Each launch starts a detached process that removes the resource at its deadline, whether or not its container ever started; nothing is rented until that process reports that it runs.
   - It removes by name even if the record vanished, and reads a finished job's output before removing it.
   - It can still die without a word: a reboot or a hard kill ends it, and one live run found it dead for a reason not yet known.
   - `wait`, `stop`, `remove`, `sweep`, `cleanup` and the next session start a new one for each open job whose own has ended, which its file lock shows at once (`rearm` does only that), and `status` says which job has none or is past its deadline.
   - Until one of those runs, such a job has no local bound, so run `status` after closing or restarting the agent.
7. **Floating limit** (`--idle-stop SECONDS`, which the `run` skill adds unless you want the job to run unattended).
   - Every `wait` call pushes it forward.
   - When none has come for that long, because the agent crashed, hangs, or sits at a question nobody answers, the watchdog saves the output so far and removes the machine; the record then reads `abandoned`, or how the job itself ended when it had just finished.
   - A call that comes back before the stop is sent keeps its job.
   - It needs this computer: only the time it is awake counts (a sleep that falls into a provider call can count for up to 5 minutes), a watchdog that had to be started anew counts from its own start, and with the computer off or the watchdog dead only the deadline is left.
   - It never extends the deadline.
   - Each job has a limit of its own, so an agent that follows several has to wait on each of them in turn.
8. **Provider-side deadline**, per the table above, for when this machine is gone.

> A pod or instance whose container never starts, for example because its host cannot pull the image, has no deadline of its own: RunPod offers no create-time option that deletes a pod after a time.
>
> - With your computer on, such a job is given up as `never-started` once 15 minutes have passed since it was rented and the provider still says that there is no container: at once by a waiting call, within about 5 more minutes by the watchdog, and sooner under another name when the floating limit or the deadline comes first.
> - Every job prints a start line before its own output; once that line was read, the job is never given up this way, also when it prints nothing more or the provider later says that the container is gone. A `wait` that returns `NEXT=retry` then warns that the machine still bills.
> - With your computer off, only the next `sweep` or your balance ends it; run one when you are back.

- `jobs-runner cleanup --only <job>` removes just the named jobs, by the same path as removing all of them, so a job rented under another Modal profile is found too.
- `GONE=` means you have a record that the job was removed, at least one provider was listed, every provider with a client installed here was listed, and none shows it under the account or profile signed in now; a `WARN=` beside it names the providers with no client. Anything else, a name you have no record of included, is reported as `NOT_LISTED=` and counts as unresolved.
- Outside a Claude session on Codex, run `$jobs-runner:cleanup` instead of the bare command.
- `jobs-runner sweep --all` asks every provider and removes expired resources on demand (a bare `sweep` with nothing recorded as open says `SWEEP=not-checked`); `/jobs-runner:cleanup` (Codex: `$jobs-runner:cleanup`) also removes running ones after one question.
- Nothing is scheduled on your machine; for a recurring check, run that command from your own scheduler.

A resource bills for up to about 10 minutes beyond the job timeout (cold start allowance) before the deadline removes it. A prepaid balance or a provider spend limit is the last bound if every control above fails.

## Where things are kept

| What                                                                                          | Where                                                                                                     |
| --------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| open and closed records, requests and frozen uploads, saved output, watchdog and cleanup logs | `~/.local/state/jobs-runner/` (Windows: `%USERPROFILE%\AppData\Local\jobs-runner\`), readable by you only |
| result files a job was asked for                                                              | `<checkout>/.temp/jobs-runner/results/<job>/`                                                             |
| diagnostics for later investigation, one JSON Lines file per month                            | `journal/` in the state folder                                                                            |
| the empty folder each provider client call starts in, removed after the call                  | `clients/` in the state folder                                                                            |
| removal orders, and when each agent session or its approval ended                             | `ordered/` and `ended/` in the state folder                                                               |
| file locks: one held by each live watchdog, one taken for each record write                   | `watchdog/` and `locks/` in the state folder                                                              |

- The state folder belongs to you, not to a project: a repository cannot ship records, cleaning a project does not lose them, and `status`, `sweep`, `cleanup` and the session hook cover every project. It follows from your home folder only; no variable moves it.
- A checkout that is gone, or one with a link anywhere on the result path, gets its result files in the state folder instead, with a `WARN=` line.
- A request is launched only from the checkout it was quoted in (`REFUSED=checkout`).
- No record, output or journal in the state folder is pruned, so past jobs can be investigated; delete what you no longer need, but keep the job records and requests of the last 24 hours: the total of an agent session's approval is added up from them.
  - Each journal line is one event with its time, process id and command: `start` (Claude Code or Codex, session id, checkout, arguments), `line` (what the command printed), `call` (provider client call, exit status, seconds), `stderr` (last error lines of a failed call), `trace` (a crash) and `end` (exit status, seconds).
  - Join a job to its approved terms through the `request` field of its record and `requests/<request>.json`.
- The journal is masked before it is written: values of credential variables, labelled keys and tokens and long key-like strings read `[REDACTED]` (it errs toward hiding, so a word after `basic` or a count after `--max-tokens` can read so too, and an unbroken word over 1,000 characters, counted after credential values are replaced, hides itself and the rest of that text).
  - A provider client's reply is not written, except up to 300 characters, masked, of a failed call's answer.
  - Masking is by shape: a key in a form it does not know, such as a `Digest` header or a header pair, and a credential value under 6 characters stay readable, so treat the file as private.
  - A job stopped or cleaned up before any `wait` read it has no saved output under `logs/`.
- Removing the plugin leaves the state folder; delete it once `status` shows nothing open.

## Several experiments on one machine

Renting anew costs start-up time, a repeated install and, on a busy marketplace, sometimes several tries. Two ways avoid it:

- **Experiments known up front, on every provider:** put them into one script with one setup. One approval shows all of them, one machine runs them.
- **A machine kept warm, on Modal:** `--keep-warm SECONDS` (60 to 3600) keeps the machine after its command and waits that long for a further experiment, which runs in the same working directory with everything the earlier ones installed. `jobs-runner next <job> --command '...'` writes its question, and `launch` hands it over once you approve. Nothing new is rented: the cap, the deadline and the job timeout cover all experiments and the time between them.

What holds for a machine kept warm:

- It **bills while it waits**.
  - It ends by itself after the waiting time, at the job timeout, when the floating limit runs out, or with `jobs-runner stop <job>`; every removal above applies unchanged.
  - The time you take to answer a question counts as waiting, so choose it long enough. A longer gap means a new machine.
- Each further command is a question of its own, unless you approved the agent session.
  - Only the agent session that rented the machine can hand one over, one at a time and only after the result before it was read.
  - One that got no answer can be launched again: the same approval never runs a second time, also when Modal replaced the container in between.
- A further experiment uses the machine's own GPU, image, upload and secrets, and its question names those secrets. Another choice of these needs a new quote.
- Each experiment has its own result line, result folder (`results/<job>.<number>/`) and saved output (`jobs-runner log <job>.<number>`).
  - They are kept when the machine is then ended for another reason, which `ENDED=` names.
  - A removal somebody asked for does not read the output first: it keeps what was already saved, by a `wait` or by the watchdog a few minutes after the experiment, so read a result before you stop the machine.
- Experiments share the working directory. A file you ask for that an earlier experiment left is still brought back, with a `WARN=` line, so write to a new folder in each one.
- Interrupting a `wait` or a hand-over asks for the removal of the whole machine; `RELEASE=` says whether it is gone.
- If Modal restarts the container, its first command may run again and a later one be lost. Once a `wait` or a hand-over sees the restart, the machine takes no further experiment (`REFUSED=restarted`, `NEXT=stop`) and still bills until it is stopped or its time is over.
- An experiment the machine never confirmed and that left no output is reported as `RESULT=not-confirmed`.
- RunPod and Vast.ai refuse the option: RunPod's way in is SSH and Vast.ai's `execute` runs only a restricted set of commands. The plugin opens no port and lets no machine fetch commands, since either could run something you never approved.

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

## Limits

- On a home folder that takes no file locks (some network file systems), a watchdog ended early is not noticed; the deadline bound of a running one is unchanged.
- A due stop can wait on the disk your home folder is on:
  - The record, the removal order and the journal line are written before and around the provider call, so a home folder that stops answering (a network disk) can hold the stop back until it answers.
  - Only a slow checkout or result folder is limited to 10 seconds.
  - The provider-side deadline is then the only bound, and a RunPod or Vast.ai machine whose container never started has none.
- Never type a key on a command line. An unknown option is refused without its value, but a refusal raised after the line is read can repeat what it refused, such as a `--gpu`, `--image`, `--fetch` or `--script` value or a job name, and the journal keeps arguments masked by shape only.
- The `jobs-runner` command drops `PYTHONPATH` entries before its own imports and runs the helper isolated. What Python imports while the command starts, such as `sitecustomize`, still comes from `PYTHONPATH`.
- A RunPod or Vast.ai job takes no upload and no secret; its command must fetch its own code. A pod script is at most 8 KiB.
- A result archive above 1 MiB (384 KiB on Vast.ai) is not sent; the command must store it itself. Result files are read once and capped at 32 MiB and 10,000 files and folders before packing; overlapping `--fetch` paths count once, and a path that is absent when the job ends is named in a `WARN=` line. Vast.ai's log also cuts the job's own lines at 500 characters.
- The approval needs every command in a 1,500-character question; a longer command is refused, never shown in part.
- The approval gate and the permission rules are discipline, not a security boundary. `/jobs-runner:setup` can add deny rules for renting around the plugin; a script that calls a provider is still not stopped.
- Modal needs image builder `2025.06` or newer; the plugin sets it per call and leaves your workspace default alone.
- Native Windows has not been run live.
- Redaction replaces exact secret values only: an encoded or split value passes, and a result file holding a value is not sent back. It guards against accidental prints, not against the job's own code.
- Interrupting a launch or a wait stops its job, through `/research:run` too.
  - An interrupt in the first moment of a `wait`, before it prints anything, can leave the job running; check `jobs-runner status`.
  - Ending or clearing the session starts a background removal attempt, which is not a guarantee: `status` shows what is still open.
- A RunPod or Vast.ai machine whose container never starts is removed only from this machine, so it must stay on.
- A job can print its own exit line or result markers; they carry the job's name, which it is never told, so that is a deliberate act, not an accident.
- Every image needs `bash` and `python3` 3.7 or newer: a small supervisor on the machine runs the job, redacts and packs. A custom image also needs `mktemp`, `base64` and `gunzip`. Without `bash` and Python the job does not run and says so; a supervisor that fails says so too (`AIRIG_SUPERVISOR_FAILED`).
- A container that starts late gets less job time, on every provider: the job and its packing end 30 s before the deadline, and one with no time left is not started and is reported as a timeout.
- A job ends when its command does; processes it left running are ended, and output they print afterwards is dropped.
- A Modal job quoted without `MODAL_ENVIRONMENT` records the environment active at that moment and shows it in the question. Only when Modal names no single active environment does the profile's default decide where the job is looked for, and the question says so.
- Records of another machine or another user account are not known here: only an account-wide `sweep --all` or `cleanup` finds those jobs.
- Account-wide cleanup sees the Modal profile active now, plus those recorded by open jobs. When the active profile cannot be listed, a cleanup still removes the jobs recorded under another one, while a sweep leaves them to their watchdogs.
- RunPod and Vast.ai jobs record the account id (read from `runpodctl user` and `vastai show user`, the id only, never a key); a removal under another account cannot prove a job gone and says so. A listing taken while the account cannot be read proves nothing either: the job stays open and is retried.
- The quote shows the account id and a launch under another account, or one that cannot be read, is refused (`REFUSED=account`, or `REFUSED=account-unread`, after which launching again is enough); a Modal quote shows the profile, environment and config file in the same way, and the hand-run `STOP_CMD=` and `CHECK_CMD=` set or unset exactly those.
- A RunPod pod whose hourly rate cannot be read, or is not above 0, after the create keeps running, and the launch prints a warning that the price is not confirmed; the approval question says so beforehand.
- In Claude Code the approval options carry fixed descriptions, `Rent and run exactly what the question shows` and `Rent nothing`, and between them `Also start later jobs without asking, within the session limits the question shows` when the question offers a session approval; a call with other options or texts is not an approval. Codex options are the two labels alone.
- The spend line while a job runs (`SPENT_USD_AT_MOST=`) uses the approved price, not the rate of the machine rented.
- A job whose stop failed is retried by the watchdog (every minute until a listing proves it gone; from 24 hours past the job deadline it gives up once five more removal tries have been made, or 60 turns have failed before reaching one) and by every sweep without waiting for its deadline; unless you ordered the removal, the watchdog first reads what the job has printed since, which delays each retry by up to 30 s. The record keeps the reason the job was first ended for.
- A job that ended while no call was waiting is removed by the watchdog within about 3 minutes, its output and result files kept; the next `wait` shows them.
- A teardown saves a `stopping` record before its first call (a floating-limit removal, which a waiting call may still call off, before its first stop), so a kill no handler sees (a host kill, out of memory) leaves a record the watchdog or a sweep takes over after 4 minutes.
- Every call of a teardown is capped at 45 s, and a call that cannot leave 150 s for it refuses to launch.
- A Modal job runs and is removed under the profile (and environment) shown in the question; `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` in the environment are ignored by every call, `doctor` included, so that they cannot move a job to another workspace.
  - A machine set up with a token only and no profile therefore fails `doctor`.
  - A launch under another profile is refused.
- The secret guard blocks echoing a variable whose name the remote screen would redact (the names under *Files, secrets and several jobs*, in any case), except names where `TOKEN` is followed by `S` or `IZER`, such as `MAX_TOKENS` and `TOKENIZERS_PARALLELISM`.
- A record counts only when its name has this plugin's own form and is its file's name, its fields have their own types, and text read from it is escaped before it is shown.
  - A damaged record is never proven gone by an empty listing: check the provider and delete the file.
  - A stored request whose values changed, or have another type, is refused (`APPROVAL=changed`).
- A recursive content search (`grep -r`, `rg`, `ag`, `ack`) or the Grep tool rooted at the home folder, above it, or at a folder that holds a credential store is refused by the secret guard; a search inside the project is not.
  - From a folder that holds a store, a recursive search passes only when it names an existing folder or file that does not directly follow an option: `rg token work`, not `rg token`.
  - A plain `cd` earlier in the command is followed.
  - A search started through another program, such as `xargs rg`, is not recognised.
- A secrets file is looked for where the shell would find it: after a plain `cd`, and through an unquoted `*`, `?` or `[...]` pattern.
  - A command too long, or naming too many files, to check within the host's hook time limit is refused.
  - Not followed: a path held in a variable other than `HOME` or printed by another command, `pushd`, `cd` with an option or inside `{` or `if`, `{a,b}` lists, `**` below one level, a path opened by code inside a script, and a copy of a whole folder that holds a store.
- The secret guard blocks some harmless commands that quote text such as `$(env)`, as it errs towards blocking; a quoted pattern of `grep`, `rg`, `ag`, `ack` or `git grep` passes.
- Session-end removal on Codex relies on the hook's session id matching the thread id recorded at launch; not yet run live.
- Codex on Windows runs the secret guard (and says at session start when Node.js is missing, so the guard is off) but no session hook: check the open records through the plugin launcher before ending a session there: with this checkout as the current folder, run `status` with `<plugin folder>\bin\python.cmd -I <plugin folder>\bin\jobs_run.py`, where `<plugin folder>` is the installed plugin.
