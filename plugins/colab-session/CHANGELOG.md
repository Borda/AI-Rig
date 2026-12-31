# Changelog

## 0.6.3

- **Two runs at once no longer trip over each other's records on native Windows**: a call could end with an operating system error when another call was reading its record at that moment, and leave the record open. The call now tries again for about a second before it reports the error.

## 0.6.2

- **`/colab-session:status` describes leftovers correctly**: a runtime this checkout recorded is no longer called unproven, and a record that could not be read is counted once instead of also as an unknown holding.
- **The stop command can be copied**: `status` prints it on one line. A long one was wrapped, so a copy of it could break.
- **Outputs and finished notebooks come back on native Windows**: every download ended with `cannot use the files here: The system cannot find the path specified` and asked to be repeated, so nothing arrived however often it ran.

## 0.6.1

- **The warning about a runtime left allocated is now visible in Claude Code**: it ran when you quit, where Claude Code shows nothing a hook prints and stops it after 1.5 s, so nobody saw it. It now appears at the end of a turn, as on Codex, once per session for each change in what it reports, with the stop command. A runtime that a turn cut short left behind is named after the first turn of your next session there.

## 0.6.0

- **Notebooks run as they are**: `request --notebook` and `batch --notebook` run a whole `.ipynb` in a Jupyter kernel on the runtime, until done within the approved runtime minutes instead of the 480 s of a command, and say which cell is running. The executed notebook comes back, also after a failing cell or one that fills the runtime's disk. `userdata.get`, `files.upload_file` and `output.eval_js` wait for a browser that is not there, so they fail at their cell instead of billing until the time is up. A runtime whose runner died or never started is released at once.
- **Trained weights come back whole**: a file named with `--fetch` arrives complete up to 2 GiB instead of being cut above 10 MB. It travels in parts, a retry goes on after the parts that arrived, and a damaged copy is never saved. What arrived is not downloaded again, and a file that keeps stalling does not hold up the others. When no part comes in two calls, or in five while parts of a file are already here, because the runtime's disk is full, its kernel hangs or the file service refuses them, the files are downloaded in one piece; a `.ipynb` then keeps its content but not its exact bytes (`reformatted=1`).
- **An interruption no longer costs your results**: a lost connection, a lapsed sign-in or a full local disk keeps the runtime until the results arrived or the approved minutes end, and `fetch` asks for the same call again when the file service is away. The run skills give up on files only after five calls without anything new that took at least 30 minutes together, and failed answers do not count.
- **! BREAKING: the plugin sends no keys any more**: `--env-file` is gone, an `--include` that holds a credential file (an env file, a private key, `credentials.json` and the like) is refused, and so is a command that holds a key. The Google Colab CLI alone holds your Google sign-in. A command or notebook that needs a key fails where it uses it.
- **One session approval covers every run**: `Approve agent session` used to cover one run name, so each new name asked again. It now covers later requests under any run name for the same repository and hardware, while all of them together stay within the limits you approved; with several approvals, the newest one sets the limit. When only room is missing, `request` prints `SESSION_LEFT=` with what is left. A running job is not stopped because another run took room; with a unit limit, runs side by side count each other's units. A new include, an upload of uncommitted changes, a larger limit or a run name you declined still asks.
- **The question says what it covers**: with a unit limit, the question of a notebook says that a reached limit ends it. A question about one commit (`--commit`) lists the names in that commit that look secret, also when you deleted the files since, and no longer starts a runtime just to ask again. A session approval for one commit covers only that commit.

## 0.5.4

- **Your approval in the Codex terminal counts**: Codex repeats only the first 512 bytes of a question beside the answer, on one line, so an `Approve` there was refused as missing. It now counts when the answer belongs to the exact question that was asked, in both forms Codex writes an answer in. The agent also keeps its turn open while it waits, for 30 minutes at most, because the prompt closes when the turn ends. A later line of the record that was cut short no longer leaves an approval standing when it may hold a `Decline`.

## 0.5.3

- **A command split over lines is read as one**: the secret guard joins a line ending in `\` to the next, as the shell does. A recursive search written that way is no longer refused on native Windows for no reason, and on every system a search of your home folder or a secrets file name split across two lines is now caught.

## 0.5.2

- **A session approval covers only what you saw**: after `Approve agent session`, a later request that adds a program scope entry, a tracked file whose name looks secret or an env key too short to redact now asks again instead of uploading without a question.
- **A damaged transcript line cannot hide a Decline**: on Claude Code, an approval no longer counts when a later unreadable transcript line still shows part of a question or an answer, so you are asked again. A line nested too deep to read no longer ends the call with an internal error.
- **Your state file is not overwritten**: when another program replaces the state file with content that is not a JSON object during a call, the call stops with an error and leaves the file as it is.
- **Same answer on every run**: when two transcripts of one session are equally old, the approval is always read from the same one. A refused include or fetch destination that has several problems always names the same one first.

## 0.5.1

- **One runtime serves all planned runs**: before allocating, the run skill now outlines the runs it intends to make and, with two or more, asks to keep the runtime for them instead of releasing and allocating again, which Colab may refuse or leave pending. It releases after the last planned run, and between runs only for very expensive hardware (`A100`, `H100`, `G4`) with a wait of tens of minutes or more. A possible later need does not hold a runtime. A kept runtime bills while idle.

## 0.5.0

- **Keys stay out of the conversation**: a secret guard hook, on by default in Claude Code and Codex, blocks the common tool calls that would open a credential store such as the Colab or Google Cloud sign-in, or a secrets file such as `.env`, dump the environment or run a command that prints a key, including echoing a variable whose name holds a credential word such as `TOKEN`, `SECRET` or `PASSWD`, in any case, or reading the Hugging Face token store. Without Node.js the guard is off, and Codex says so at session start, also on native Windows. It is a speed bump, not a security boundary. It looks for a secrets file where the shell would find it, also after a plain `cd` or through a `*`, `?` or `[...]` pattern, refuses a recursive search from a folder that holds a credential store, and refuses a command too long to check in time with a request to split it.
- **Approval cannot be hidden by a twin ask**: on Codex, two identical questions in one call with one left unanswered, or answered with anything but Approve beside an Approve, no longer count as approved. Neither does one question answered two different ways, an Approve followed by a later transcript line that carries a reply or a question but cannot be read, or a transcript that records a spawned thread on any line.
- **Codex on native Windows**: the skills name the `bin/python.cmd` launcher, so a step there reaches the helper and is refused with its reason instead of failing to start.
- **A refused command line keeps values to itself**: a value passed the wrong way, such as `--env HF_TOKEN=...` to a subcommand that takes none, is shown as `<value>` instead of being repeated into the conversation, and a wrong limit value is not shown at all.
- **Project files cannot stand in for Python modules**: run with `PYTHONPATH` naming a project, the `colab-session` command no longer imports a same-named file from there in place of a standard module. The interpreter's own library stays on the search path. What Python imports while it starts, such as `sitecustomize`, still comes from `PYTHONPATH`.

## 0.4.1

- **Refusals tell their cause**: a refused allocation now records why in its registry entry (`cause`: `entitlement`, `too-many` or `capacity`), so a refusal that waiting cannot clear is told apart from one that may; older entries without it stay readable. When the capacity wait ends, the failure prints `REFUSED_IN_ROW=<n> hw=<types> since=<UTC time>` for the run's newest attempts that were all refused for capacity, also across hardware types; a refusal for another cause, or an older entry with no cause, ends the count, and `since` shows how long the streak spans.
- **Spend counts the last stretch**: the release now keeps the balance its verifying listing read, also when the release could not be verified. Before, a run approved without a unit limit only had the balance from before approval, so `units_spent` showed 0 after billed jobs (seen in 3 of 7 recorded runs); the stored figure and any later unit limit now include the stretch up to the stop (unmeasured on a live runtime). The figure is the account balance's drop, so runs that overlap each count the other's spend.
- **Balance age in the approval**: a balance read more than 10 minutes before the request is shown with its age (`read 23 h ago`), so a later request of a run is not approved against a stale figure.
- **Timeout warning**: a result holding a killed run now prints a `WARN=` that repeating the command with the same timeout times out again, so it is not resubmitted unchanged.

## 0.4.0

- **CPU and High-RAM runtimes**: you can now ask for a Colab CPU runtime (`cpu`) or the High-RAM machine shape (`cpu+highram`, `T4+highram`, `G4+highram`, `H100+highram`, `A100+highram`; needs Colab Pro or Pro+) wherever a hardware type is accepted, and `hardware` lists them (`HW_CPU=`, `HW_HIGHRAM=`). A CPU runtime is used only when you ask for one: a task that merely lacks a local GPU never routes to it, and a program's `accelerator: cpu` stays local unless the route is explicitly Colab. `L4`, `v5e1` and `v6e1` offer one shape, so `+highram` on them is refused. `up` refuses and releases a High-RAM runtime that Colab lists with the Standard shape, and a CPU baseline (recorded as accelerator `none`) no longer reads as a changed environment.
- **Approval option renamed**: the session-wide choice in the Colab approval question is now `Approve agent session` (was `Approve session`), so it reads as a grant for the agent session and not for a Colab session; it covers the same later requests of the run, and an answer recorded under the old label no longer counts, so a pending run asks once more.

## 0.3.1

- **Untrusted fence**: relayed Colab CLI output now defuses every spelling of the closing marker (upper case, repeated spaces, numeric character references); before, only the exact lowercase single-space form was broken, so remote output could close the fence early.
- The Colab approval question now offers `Approve once`, `Approve session` and `Decline` in Claude Code. `Approve session` also covers later requests of the same run for the same repository and hardware, with other commands allowed, so you are asked once instead of for every request. A later request must keep its limits within the grant, add no uncommitted upload, include or env file the grant did not show, and fit inside what the grant leaves after the run's earlier use; anything else asks again. `request` prints `APPROVAL=session` when no question is needed. A later `Decline` to the granting question revokes it. Codex keeps `Approve` and `Decline`.

## 0.3.0

- `/colab-session:status` (Codex: `$colab-session:status`) shows what the signed-in Colab account holds right now in one read-only call: the compute-unit balance, hourly rate and hours of runway, every active runtime with its accelerator, shape, variant, age and owner, and any runtime this checkout's records still hold with its exact stop command. A failed listing is reported as such, never as no sessions. It allocates, uploads and releases nothing.
- A refused or failed allocation is no longer left unverified because another run of the same account allocated at the same time: an assignment listed under another run's allocation name is not this attempt's. An attempt that stays unresolved names the unproven endpoint instead of a transport fault, and its record settles at the next listing that shows the endpoint gone or owned by another run.
- The helper starts `git`, `uvx`, `nvidia-smi` and `taskkill` from the system `PATH` only, resolved to a full path before launch, so a same-named program in the working directory is never run and a Git call that stalls is stopped with its child processes.

## 0.2.0

- Ask to run your GPU tests on Colab: the skills work out the test and setup commands from the repository, and report skipped GPU tests as not proven.
- The approval question now shows each command you approve, whole, and says whether uncommitted changes are uploaded; a request whose commands do not fit is refused, and uploading uncommitted changes needs that approval. After a working-tree approval, `batch` and `sync` without `--worktree` are refused instead of uploading the last commit. A request file written by 0.1.0 is no longer accepted: run `request` again.
- A release is no longer reported verified when Colab counts more active runtimes than it lists, or when you have switched Google account since the runtime was allocated, or while it was being allocated. Such a record is settled by the account that lists the runtime once that sign-in can be read, and is not used as the run's runtime before then; when neither account lists it, `orphans --dismiss <name>` closes it with its allocation time still counted against the approved minutes. The same holds for a start that was cut short, or could not write its record, before the account was saved; such a start is never reported as an account switch. After an account switch, `up`, `sync`, jobs, `down` and the runtime listings name the switch with the sign-in steps instead of reporting the runtime gone or Colab unreachable, and runtimes the other account already had are never offered as candidates to stop.
- A job now ends inside the approved runtime minutes, also when uploading or starting it was slow. Repeats share the time left, none starts with less than 30 s of it (or its own shorter limit), and the result names a shortened limit and every run that the limit cut short or never started, also when a later call delivers it.
- A signal after a job's result was printed no longer reruns the job, and an expired sign-in during `down` is named.
- Setup and availability checks need fewer steps: `/colab-session:setup` adds its permission rule without asking, and a check that cannot reach Colab shows the CLI's own error lines. Codex skills run Colab calls outside the sandbox and run approved calls themselves instead of through a spawned agent; a check blocked by the sandbox reports `reason=sandbox` instead of an unreachable Colab, other blocked calls add `SANDBOX=1`, and Codex runs the check itself instead of handing you the command.

## 0.1.0

- Run GPU and TPU jobs on Google Colab in Claude Code or Codex without a browser session.
- Approve uploads and spend before a runtime is used. The run skills and agent handoff renew a failed approval at most once per step and use `--auto` for automatically chosen runs.
- After approval, run the job, downloads and release in one resumable batch. Invalid output paths or missing approved setup are refused before allocation, and every failure prints a next action, on interrupts too.
- One gated call works on a run at a time. A competing call returns `LOCKED=1`, `HOLDER=` and `CHECK_CMD=` at once. After three held-back replies in a row from other holders, the skills run no `down`, report release as unverified and show the check command.
- A run belongs to the first state file that uses it. A second file gets `REFUSED=state-file`, a state file cannot be switched to another run (`REFUSED=state-run`), and `registry` is not accepted as a run name.
- Runtime release is verified. `RELEASE=` covers the whole run, and any `.json` entry in the active registry keeps it unverified whatever the entry holds. After checking assignments, you can remove an unreadable entry named for your run or matching no allocation name.
- A stop the helper owes (a runtime or unit limit, a changed environment, a hung job, the end of a batch) is sent even when saving a result fails or a local file cannot be read. The output then shows `WARN=`, and `UNSAVED=job:<id>` for a result or logs that could not be saved.
- Runtime minutes and units are capped per approval. Allocation time that cannot be read counts as the minutes cap reached, and nothing is allocated until the named path is fixed or removed.
- Each allocation gets its own name, so stopping a runtime by name cannot reach another checkout's runtime or an earlier attempt's.
- Uploads refuse a hard link to the run's local key, and an upload or job whose end was not seen keeps the runtime locked until it settles.
- Get setup and sign-in guidance from `/colab-session:setup`. With `COLAB_AUTH=adc`, every printed stop and check command carries `--auth adc`.
- A hook warns about each unresolved allocation: at session end in Claude Code, and at the end of a turn in Codex once you trust the hook (it needs Node.js).
- In Claude Code, each spawned agent gets a note on handing GPU work back to the lead.
