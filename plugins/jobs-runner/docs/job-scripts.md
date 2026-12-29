# jobs-runner — job scripts

[📖 jobs-runner README](../README.md)

What a job script must hold, what is optional, and the templates to start from.

## Start from a template

| Template | Use it for |
| -- | -- |
| `single` | one setup and one command |
| `multi` | one setup and several experiments on one machine |
| `fetch-public` | code cloned from a public repository at a fixed commit |

```bash
jobs-runner template multi > job.sh
jobs-runner check job.sh
```

Quote it by uploading it, because the approval question shows a `--script` whole and has room for only a few lines:

```bash
jobs-runner quote --provider runpod --gpu "<id>" --timeout 3600 --upload job.sh --upload train.py --include-untracked --command 'bash job.sh' --fetch results
```

Upload the program the script runs and its inputs too. Replace every `CHANGE_ME`. `check` reads the script with `bash -n` and names what it leaves out. It advises and never blocks; only a script that bash cannot read fails. Without bash on this machine it says that nobody looked at the syntax.

## Required

| Part | Why |
| -- | -- |
| `set -euo pipefail` first | a failed setup step ends the job at once instead of running on a broken machine |
| `nvidia-smi` before the setup | a machine without its GPU is found in seconds |
| an install line for every tool, before its first use | Modal's default image has no `git`, `uv`, `curl` or `free`; other images differ too |
| exact versions of packages | a second run measures the same thing |
| setup output shown, not only written to a file | a file on the machine cannot be read while the job runs, and is lost when you stop the job |
| one result folder, named with `--fetch` | only what is asked for comes back |
| one line per experiment with its name and exit status, all of them again at the end | a provider keeps only the last lines of a long output |
| a failing exit status when an experiment failed | otherwise the job reads as done |

## Optional

| Part | When it helps |
| -- | -- |
| `SMOKE=1`: stop after the setup | before several jobs share one setup |
| `timeout -k 30 <seconds>` around each experiment | one that hangs does not use up the time of the others |
| a progress line every minute or so | the job prints nothing for long stretches |
| storing large results elsewhere | they are more than comes back, also with `--large-results` ([sizes](limits.md#sizes)) |

## Before several jobs with one setup

Run the setup once in smoke mode (`--command 'SMOKE=1 bash job.sh'`) on the cheapest machine that fits, and launch the others only when it ends with exit status 0. A wrong package line then fails once, not in every job.

## Getting files to the machine

- **Local files** go with `--upload` on every provider. On RunPod and Vast.ai more than a few files are copied over SSH once the machine runs ([sizes](limits.md#sizes)). The GPU bills during that copy, so send code and small data, and let the script download a large public dataset.
- **What may go where**, such as private files, credential files, untracked and ignored ones, is under [What may leave this machine](approval-and-cost.md#what-may-leave-this-machine).
