# jobs-runner — files, secrets and warm machines

[📖 jobs-runner README](../README.md)

What a job can take with it and bring back, and how to run several experiments on one machine. How much fits is under [Sizes](limits.md#sizes), and which files count as private under [What may leave this machine](approval-and-cost.md#what-may-leave-this-machine).

## Files, secrets and several jobs

| Option | What it does | Providers |
| -- | -- | -- |
| `--upload PATH` | copies the files git tracks under `PATH` into the job's directory | all |
| `--data PATH` | copies a file or folder even when git ignores it, such as a dataset; credential files never go | all |
| `--allow-file PATH` | sends one file that only shares its name with a credential, such as a translation `auth.json`; asked for every time | all |
| `--live-upload` | packs those paths again at every launch, under the same approval | Modal |
| `--include-untracked` | also sends files not yet added to git; the question names them at quote time | all |
| `--not-private` | your word that the files sent, a `--script` included, are not private; needed when the project is not proven public | RunPod, Vast.ai |
| `--allow-private` | asks you to let private files go to another party's machine; the question names the provider and says who could read them, and a session approval never covers it | RunPod, Vast.ai |
| `--large-results` | copies the `--fetch` files back over SSH, for more than the job's output holds | RunPod, Vast.ai |
| `--min-cpu N`, `--min-ram GB` | rents only a machine with that many CPU cores and that much memory; the question names both | Vast.ai |
| `--fetch PATH` | brings the job's files back to `.temp/jobs-runner/results/<job>/` of the checkout | all |
| `--secret NAME` | lets the job read a secret you stored at the provider | Modal |
| `--runs N` | one approval covers N launches; on Modal their worst cases are added up against the cap | all |
| `--session-usd TOTAL` | also offers to approve the agent session, up to that total | Modal |
| `--session` | also offers to approve the agent session, limited by the balance | RunPod, Vast.ai |
| `--idle-stop SECONDS` | ends a job early once no agent has waited on it for that long (600 or more) | all |
| `--keep-warm SECONDS` | after each experiment, keeps the machine that long for a further one | Modal |

- `/research:run --compute=jobs` (requires `research` plugin) measures a research campaign this way.
- A live upload sends what git lists at each launch, so a file created after the quote goes too, unnamed in the question; use a frozen upload (no `--live-upload`) when that matters; the research route always uploads live, because the code changes between its measurements.
- `--script` files are sent whole whatever git says about them; the question says when git does not track one.
- A whole-checkout upload (`--upload .`) also leaves out `.temp/`, `.cache/`, `.experiments/`, `.reports/`, `.claude/` and `.codex/`.
- Ignored files are never uploaded by `--upload`, only by `--data`; a `--script` file is read from the checkout whatever git says about it.
  - Credential-named files (`.env`, `*.pem`, `kaggle.json`, provider key stores and the like) never go even when tracked: a path naming one is refused, a whole-checkout upload leaves it out and the question says so, as it does for links, submodules and names with control characters.
  - An upload is frozen at quote time; it is refused (`REFUSED=git`) when git cannot list the files' modes.
- The approval question is at most 1,500 characters and holds every command whole, so that you see all of what you approve.
  - A command or a list of untracked files that does not fit is refused when quoting: put long steps in a script file of the checkout, upload it (`--upload`) or fetch it from a pushed ref inside the command (the question shows the command that fetches it, never the fetched text), and run it with a short command; `--script` sends its text whole, so it does not shorten the question.
  - A command or script that holds the value (6 characters or more) of a credential variable of this machine is refused with `REFUSED=secret-in-command`, naming only the variable. So is a file name that holds one, unless the value is a plain word or number: `postgres_setup.md` goes although a local database password is `postgres`.
  - No part of a path may end in a dot or a space, because Windows opens another file under such a name.
  - Tracked file names are listed as far as room allows, always with their count and size, and for a frozen upload with their digest.
  - Every value in the question is shown as what it is: only printable ASCII appears as it is; a backslash, a tab, a newline and every other character appear as an escape such as `\\`, `\t` or `\u2028`, a run of more than two spaces inside a line shows its rest as `\x20` (indentation of up to 8 is kept), and every list item is in double quotes.
- Files too large for the start command are copied over SSH after the machine has started. A copy that breaks goes on where it ended, also after the command that launched the job has ended; `wait` shows how far it is.
- With `--large-results`, or when the upload went over SSH, results are copied back over SSH and the machine is removed once they are here. A broken copy is tried again. When it stands still for 5 minutes, takes longer than the question named, or the deadline passes, the machine is removed all the same, and results still missing are lost. So keep this computer online until they are here.
- Otherwise results travel through the job's output as one archive; when they are too large, the answer names the limit they met.
- On both ways the archive is checked against its digest and kept as `results/<job>.tgz`.
  - Only files inside the `--fetch` paths are written.
  - A file outside them, a path leaving the result folder and a name this system cannot write are left in the archive and named.
  - So are names that an agent host loads as instructions, or a tool acts on, even when asked for: `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, `AGENTS.override.md`, `GEMINI.md`, `.envrc`, `.mcp.json`, anything in `.claude/`, `.codex/`, `.agents/` or `.git/`, and a file named `HEAD`, without which git takes no folder for a repository.
  - A link in the results is never sent back, on every provider. A `WARN=` line names it with what it leads to, ten at most of those whose file came back and ten of the others, and counts the rest. That file comes back when it lies in a `--fetch` path itself, such as `out/epoch3.pt` behind `out/last.pt`; otherwise the result counts as missing.
  - When the files cannot be written here, such as on a full disk, `ARCHIVE=` names where the archive lies: mend that and run `jobs-runner wait` for the job again, which writes the files. One that came over SSH and could not be moved beside the results is kept for a week. When not even the archive fits, `RAW_LOG=` names the raw output, if that could be kept.
  - Never unpack the archive into a checkout: that undoes this rule.
- Inside the machine, the value of every environment variable that is named like a credential when the job's program starts, or that holds a URL with a password in it, is replaced with `[REDACTED]` in the job's output, and a result file holding one is not sent back; `AIRIG_SECRETS` is the exception, as it holds only the names of the Modal secrets asked for.
  - A value of several lines counts whole and line by line, from 6 characters up.
  - A name counts when it holds `TOKEN`, `SECRET`, `PASSWORD`, `PASSWD`, `API_KEY`, `ACCESS_KEY`, `PRIVATE_KEY`, `CREDENTIAL`, `AUTH` (not `AUTHOR` or `AUTHORITY`), `COOKIE`, `DSN` or `WEBHOOK`, or ends in `_KEY`, `_PAT`, `_PASS` or `_PWD`.
  - **A secret stored under any other name, one the job sets itself, or one shorter than 6 characters, passes.**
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
- RunPod and Vast.ai refuse the option: RunPod's way in is SSH and Vast.ai's `execute` runs only a restricted set of commands. The port a job opens for large files takes files and no command, and no machine fetches commands, since either could run something you never approved.
