# jobs-runner — teardown and state

[📖 jobs-runner README](../README.md)

How rented machines are removed, what is proven about it, and where records and results are kept. The stages of a job and the states of its record: [the life of a job](lifecycle.md).

## How nothing gets left behind

![jobs-runner run: quote, approval, launch gates, wait, teardown and release proof, with every refusal and end that affects spend (animated)](../assets/images/run-arch.svg)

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
7. **Floating limit** (`--idle-stop SECONDS`, which the `run` skill adds unless you want the job to run unattended). Results on their way back over SSH hold it off while they arrive: not once they stand still for 5 minutes, and never longer than the time the question names for bringing them back.
   - Every `wait` call pushes it forward.
   - When none has come for that long, because the agent crashed, hangs, or sits at a question nobody answers, the watchdog saves the output so far and removes the machine; the record then reads `abandoned`, or how the job itself ended when it had just finished.
   - A call that comes back before the stop is sent keeps its job.
   - It needs this computer: only the time it is awake counts (a sleep that falls into a provider call can count for up to 5 minutes), a watchdog that had to be started anew counts from its own start, and with the computer off or the watchdog dead only the deadline is left.
   - It never extends the deadline.
   - Each job has a limit of its own, so an agent that follows several has to wait on each of them in turn.
8. **Provider-side deadline**, per the [provider table](../README.md#providers), for when this machine is gone.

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

A resource bills for up to about 10 minutes beyond the job timeout (cold start allowance) before the deadline removes it. A job with files over SSH also has the time its question names for sending and for bringing back, up to about 80 minutes more for the largest files. A prepaid balance with automatic top-up off, or a provider spend limit, is the last bound if every control above fails.

## Where things are kept

| What | Where |
| -- | -- |
| open and closed records, requests and frozen uploads, saved output, watchdog and cleanup logs | `~/.local/state/jobs-runner/` (Windows: `%USERPROFILE%\AppData\Local\jobs-runner\`), readable by you only |
| result files a job was asked for | `<checkout>/.temp/jobs-runner/results/<job>/` |
| diagnostics for later investigation, one JSON Lines file per month | `journal/` in the state folder |
| the empty folder each provider client call starts in, removed after the call | `clients/` in the state folder |
| removal orders, and when each agent session or its approval ended | `ordered/` and `ended/` in the state folder |
| for a job whose files go over SSH: its one-time key, the files on their way and how far they are; deleted when the job's removal is proven | `transfers/` in the state folder |
| file locks: one held by each live watchdog, one taken for each record write | `watchdog/` and `locks/` in the state folder |

- The state folder belongs to you, not to a project: a repository cannot ship records, cleaning a project does not lose them, and `status`, `sweep`, `cleanup` and the session hook cover every project. It follows from your home folder only; no variable moves it.
- A checkout that is gone, or one with a link anywhere on the result path, gets its result files in the state folder instead, with a `WARN=` line.
- A request is launched only from the checkout it was quoted in (`REFUSED=checkout`).
- The packed files of a request are dropped at the next quote that uploads, once a week has passed since the quote and since its last launch. Results that arrived over SSH but did not fit on this disk are dropped after a week too, at the next launch that copies files.
- No other record, output or journal in the state folder is pruned, so past jobs can be investigated; delete what you no longer need, but keep the job records and requests of the last 24 hours: the total of an agent session's approval is added up from them.
  - Each journal line is one event with its time, process id and command: `start` (Claude Code or Codex, session id, checkout, arguments), `line` (what the command printed), `call` (provider client call, exit status, seconds), `stderr` (last error lines of a failed call), `trace` (a crash) and `end` (exit status, seconds).
  - Join a job to its approved terms through the `request` field of its record and `requests/<request>.json`.
- The journal is masked before it is written: values of credential variables, labelled keys and tokens and long key-like strings read `[REDACTED]` (it errs toward hiding, so a word after `basic` or a count after `--max-tokens` can read so too, and an unbroken word over 1,000 characters, counted after credential values are replaced, hides itself and the rest of that text).
  - A provider client's reply is not written, except up to 300 characters, masked, of a failed call's answer.
  - Masking is by shape: a key in a form it does not know, such as a `Digest` header or a header pair, and a credential value under 6 characters stay readable, so treat the file as private.
  - A job stopped or cleaned up before any `wait` read it has no saved output under `logs/`.
- Removing the plugin leaves the state folder; delete it once `status` shows nothing open.
