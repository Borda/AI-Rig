# jobs-runner — limits

[📖 jobs-runner README](../README.md)

What the plugin cannot do or cannot guarantee.

## Sizes

| What | Modal | RunPod | Vast.ai |
| -- | -- | -- | -- |
| Files sent in one job | 20 MiB | 2 GiB | 2 GiB |
| of these inside the start command, packed | all | about 15 KB | about 15 KB |
| Script | no limit of its own | 8 KiB | 8 KiB |
| Results through the job's output, gzipped | 1 MiB, from 32 MiB of files | 1 MiB, from 32 MiB of files | 384 KiB, from 32 MiB of files |
| Results over SSH (`--large-results`) | no | 2 GiB | 2 GiB |

On every way back the results hold at most 10,000 files and folders. A script file is at most 64 KiB, and the approval question 1,500 characters. `jobs-runner compare` prints the sizes that decide between providers (`LIMITS=`).

## Limits

- On a home folder that takes no file locks (some network file systems), a watchdog ended early is not noticed; the deadline bound of a running one is unchanged.
- A due stop can wait on the disk your home folder is on:
  - The record, the removal order and the journal line are written before and around the provider call, so a home folder that stops answering (a network disk) can hold the stop back until it answers.
  - Only a slow checkout or result folder is limited to 10 seconds.
  - The provider-side deadline is then the only bound, and a RunPod or Vast.ai machine whose container never started has none.
- Never type a key on a command line. An unknown option is refused without its value, but a refusal raised after the line is read can repeat what it refused, such as a `--gpu`, `--image`, `--fetch` or `--script` value or a job name, and the journal keeps arguments masked by shape only.
- The `jobs-runner` command drops `PYTHONPATH` entries before its own imports and runs the helper isolated. What Python imports while the command starts, such as `sitecustomize`, still comes from `PYTHONPATH`.
- A RunPod or Vast.ai job takes no secret. Files that do not fit inside its start command are copied over SSH.
- What a copy over SSH means:
  - The time for it is added to the deadline and billed: 300 s plus one second per MiB to send, up to 2400 s to pack and bring back results. Files that arrive too late, or with another digest, mean that the job never starts. A machine that never got all files is given up as `never-started` once 22 minutes and the time for sending have passed since the rental, but only on proof: it told the watchdog that bytes are missing, or its whole output does not say that the files arrived. Without that the job may be running, so it is kept until it ends or a limit removes it. No more than three times the size of an upload goes out.
  - The machine opens one port to the internet for the length of the job. It lets in only the key made for that job, and that key can only copy the job's files.
  - The machine names its own SSH host key in its output, which is read through your provider account; a machine with another key is not talked to. This protects the files on their way. It does not hide them from whoever runs the machine.
  - RunPod rents such a machine in its secure cloud only, which costs more. Vast.ai offers must have an open port and charge at most 0.03 USD per GB of traffic, which its hourly price does not hold.
  - It needs `ssh` and `ssh-keygen` on this machine, and an image that has an SSH server or can install one with `apt-get`.
- A project counts as public when `origin` lies on GitHub, GitLab.com, Bitbucket, Codeberg, Hugging Face or SourceHut, and that host lets anyone read it without a sign-in. A project on any other server, such as your company's or your own, is never proven public, also when everybody can read it. A host that cannot be reached proves nothing. RunPod and Vast.ai then need `--not-private` or `--allow-private`; Modal needs no proof.
- `compare` ranks by the speed score Vast.ai gives its cards, lent to the same card elsewhere. It measures deep learning in general, not your task; a card nobody scored is ranked by price after the scored ones. RunPod does not state CPU cores and memory, and Modal does not state its stock.
- A prepaid balance is a hard limit only while automatic top-up is off, and the provider may book charges late. A provider that does not say whether it is off gets a `WARN=` line.
- An image RunPod can never get ends the job at once only when RunPod's own lines say so in words this plugin knows; any other failure is given up after 15 minutes.
- Results above the size named under [Sizes](#sizes) are not sent; use `--large-results` on RunPod or Vast.ai, or let the command store them. Overlapping `--fetch` paths count once, and a path that is absent when the job ends is named in a `WARN=` line. Vast.ai's log also cuts the job's own lines at 500 characters.
- The approval needs every command in a 1,500-character question; a longer command is refused, never shown in part.
- The approval gate and the permission rules are discipline, not a security boundary. `/jobs-runner:setup` can add deny rules for renting around the plugin; a script that calls a provider is still not stopped.
- Name an image with a fixed version whose PyTorch and CUDA fit the card: an RTX 50 card needs CUDA 12.8 or newer. The plugin does not look into an image, and an old one fails only on the machine. Modal takes no image with Python 3.10 or older.
- Vast.ai offers are limited to machines that can run the default image: a driver for CUDA 12.8 or newer and an RTX 20 card or later.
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
- A job ends when its command does; processes it left running are ended, except one that detached itself (`setsid`, a daemon), which goes on until the machine is removed. Output they print afterwards is dropped.
- A Modal job quoted without `MODAL_ENVIRONMENT` records the environment active at that moment and shows it in the question. Only when Modal names no single active environment does the profile's default decide where the job is looked for, and the question says so.
- Records of another machine or another user account are not known here: only an account-wide `sweep --all` or `cleanup` finds those jobs.
- Account-wide cleanup sees the Modal profile active now, plus those recorded by open jobs. When the active profile cannot be listed, a cleanup still removes the jobs recorded under another one, while a sweep leaves them to their watchdogs.
- RunPod and Vast.ai jobs record the account id (read from `runpodctl user` and `vastai show user`, the id only, never a key); a removal under another account cannot prove a job gone and says so. A listing taken while the account cannot be read proves nothing either: the job stays open and is retried.
- The quote shows the account id and a launch under another account, or one that cannot be read, is refused (`REFUSED=account`, or `REFUSED=account-unread`, after which launching again is enough); a Modal quote shows the profile, environment and config file in the same way, and the hand-run `STOP_CMD=` and `CHECK_CMD=` set or unset exactly those.
- A RunPod pod whose hourly rate cannot be read, or is not above 0, after the create keeps running, and the launch prints a warning that the price is not confirmed; the approval question says so beforehand.
- In Claude Code the approval options carry fixed descriptions, `Rent and run exactly what the question shows` and `Rent nothing`, and between them `Also start later jobs without asking, within the session limits the question shows` when the question offers a session approval; a call with other options or texts is not an approval. Codex options are the two labels alone.
- The spend line while a Modal job runs (`SPENT_USD_AT_MOST=`) uses the approved price, not the rate of the machine rented.
- A job whose stop failed is retried by the watchdog (every minute until a listing proves it gone; from 24 hours past the job deadline it gives up once five more removal tries have been made, or 60 turns have failed before reaching one) and by every sweep without waiting for its deadline; unless you ordered the removal, the watchdog first reads what the job has printed since, which delays each retry by up to 30 s. The record keeps the reason the job was first ended for.
- A job that ended while no call was waiting is removed by the watchdog within about 3 minutes, its output and result files kept; the next `wait` shows them.
- A teardown saves a `stopping` record before its first call (a floating-limit removal, which a waiting call may still call off, before its first stop), so a kill no handler sees (a host kill, out of memory) leaves a record the watchdog or a sweep takes over after 4 minutes.
- Every call of a teardown is capped at 45 s, and a call that cannot leave 150 s for it refuses to launch.
- A Modal job also records the workspace its profile signs in to. When the token of that profile is replaced by one of another workspace, or the client does not name the workspace, a listing without the job proves nothing, and the job stays open.
- A Modal job runs and is removed under the profile (and environment) shown in the question; `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` in the environment are ignored by every call, `doctor` included, so that they cannot move a job to another workspace.
  - A machine set up with a token only and no profile therefore fails `doctor`.
  - A launch under another profile is refused.
- The secret guard blocks echoing a variable whose name the remote screen would redact (the names under [Files, secrets and several jobs](options-and-files.md#files-secrets-and-several-jobs), in any case), except names where `TOKEN` is followed by `S` or `IZER`, such as `MAX_TOKENS` and `TOKENIZERS_PARALLELISM`.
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
