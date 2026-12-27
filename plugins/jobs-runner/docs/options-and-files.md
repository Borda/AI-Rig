# jobs-runner — files, secrets and warm machines

[📖 jobs-runner README](../README.md)

What a job can take with it and bring back, and how to run several experiments on one machine.

## Files, secrets and several jobs

| Option | What it does | Providers |
| -- | -- | -- |
| `--upload PATH` | copies the files git tracks under `PATH` into the job's directory | Modal |
| `--live-upload` | packs those paths again at every launch, under the same approval | Modal |
| `--include-untracked` | also sends files not yet added to git; the question names them at quote time | Modal |
| `--fetch PATH` | brings the job's files back to `.temp/jobs-runner/results/<job>/` of the checkout | all |
| `--secret NAME` | lets the job read a secret you stored at the provider | Modal |
| `--runs N` | one approval covers N launches, their worst cases added up against the cap | all |
| `--session-usd TOTAL` | also offers to approve the agent session on this provider, up to that total | all |
| `--idle-stop SECONDS` | ends a job early once no agent has waited on it for that long (600 or more) | all |
| `--keep-warm SECONDS` | after each experiment, keeps the machine that long for a further one | Modal |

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

## Several experiments on one machine

Renting anew costs start-up time, a repeated install and, on a busy marketplace, sometimes several tries. Two ways avoid it:

- **Experiments known up front, on every provider:** put them into one script with one setup. One approval shows all of them, one machine runs them.
- **A machine kept warm, on Modal:** `--keep-warm SECONDS` (60 to 3600) keeps the machine after its command and waits that long for a further experiment, which runs in the same working directory with everything the earlier ones installed. `jobs-runner next <job> --command '...'` writes its question, and `launch` hands it over once you approve. Nothing new is rented: the cap, the deadline and the job timeout cover all experiments and the time between them.

What holds for a machine kept warm:

- It **bills while it waits**.
  - It ends by itself after the waiting time, at the job timeout, when the floating limit runs out, or with `jobs-runner stop <job>`; every [removal](cleanup-and-state.md#how-nothing-gets-left-behind) applies unchanged.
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
