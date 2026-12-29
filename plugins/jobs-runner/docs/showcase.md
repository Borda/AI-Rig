# jobs-runner — what you can do with it

[📖 jobs-runner README](../README.md)

Practical tasks, how to ask for them, and what real runs at each provider showed.

## Ask for the result, not for a machine

Tell your agent what you need. The `run` skill picks a machine, writes the question and does the rest.

| You want to | Say something like | What the plugin does |
| -- | -- | -- |
| train on code you have not committed | "Train this for 15 minutes on a rented 24 GB card" | sends the working copy, changed and untracked files included, when you allow it |
| use a dataset that git ignores | "Use `data/` too" | sends that folder by name, up to 2 GiB on RunPod and Vast.ai |
| get a real checkpoint back | "Bring back `out/`, it is about 90 MB" | copies up to 2 GiB of results back and checks them against their digest |
| pick the best card for the money | "Which provider is cheapest for this?" | lists live prices, stock, speed scores and your balances; nothing is rented |
| run several experiments | "Run these four configurations" | one setup, one machine, one approval, one status line for each |
| work through an evening without a question for each job | "Approve this session for Vast.ai" | later jobs start unasked, within what the first question showed |
| leave the desk | nothing | a watchdog on your computer saves the results and removes the machine when the job ends |

You see one question before anything is rented. It holds the machine, the price, the balance or cap, every file or its folder with a digest, and every command in full.

## What stays with you

Your code and data travel, your keys do not. Each row is a stop the plugin makes by itself.

| What could go wrong | What the plugin does |
| -- | -- |
| `--upload .` in a project with a `.env` or a `*.pem` file | leaves the file out and says so in the question |
| a private key saved under an ordinary name | keeps the file here when its first 4 KB show the key |
| your shell puts a token into the command | refuses the command and names only the variable |
| the code is private | sends it to RunPod or Vast.ai only when you approve that, or say that it is not private |
| the job prints a credential variable of the machine | shows `[REDACTED]` instead |
| a result file holds such a value | does not send it back |

A secret stored under a name of its own, or rewritten by the job, is not recognised. The rules: [what may leave this machine](approval-and-cost.md#what-may-leave-this-machine) and [files and secrets](options-and-files.md#files-secrets-and-several-jobs).

## From question to checkpoint

These are the commands behind the first three rows of the list of tasks above. Your agent runs them; you can too.

1. Compare. Nothing is rented:

   ```bash
   jobs-runner compare --min-vram 24 --large-files
   ```

2. Quote. This freezes the files and writes the question:

   ```bash
   jobs-runner quote --provider vast --gpu RTX_5090 --timeout 1300 --idle-stop 900 \
     --upload train.py --include-untracked --data data --fetch out --large-results --command 'python train.py'
   ```

3. Answer the question in your agent's dialog. Only your own `Approve` of that exact text starts the job.

4. Launch, then wait. Each `wait` ends after a few minutes with `NEXT=retry` while the job runs:

   ```bash
   jobs-runner launch <request>
   jobs-runner wait <job>
   ```

The end of a good run names the exit status, the folder with your files, the release and the balance:

```text
RESULT=done
EXIT=0
FILES=.temp/jobs-runner/results/<job>
FILE_COUNT=2
RELEASE=verified
BALANCE_BEFORE=49.96
BALANCE_AFTER=49.76
```

`RELEASE=verified` means that the provider no longer lists the machine. What happens in between, stage by stage and per provider: [the life of a job](lifecycle.md).

## Recorded runs

On 2026-12-28 the same training script ran for 15 minutes at each provider. It read 15 MB of data that git ignores and wrote one status line a minute with the GPU load.

| Provider | GPU | Start to result (min) | Training steps (count) | Load over the run (%) | Checkpoint size | Way back | Cost (USD) |
| -- | -- | -- | -- | -- | -- | -- | -- |
| RunPod | RTX 4090 | 16.5 | 32,680 | 87 to 100 | 85 MB | SSH | 0.24, balance before and after |
| Vast.ai | RTX 5090 | 20.0 | 44,823 | 99 to 100 after the first minute | 85 MB | SSH | 0.12, balance before and after |
| Modal | L4 | 17.5 | 11,198 | 92 to 100 | 12 KB, one layer only | job output | at most 0.26, price times time |

- **The checkpoints arrived whole.** The script printed the digest of its checkpoint on the machine, and the file here has the same one.
- **Large copies work both ways.** The same day, 200 MB went up and 100 MB came back at RunPod and at Vast.ai, with equal digests.
- **Nothing stayed rented.** Every machine of that day, failed runs included, ended with `RELEASE=verified`.

## When something goes wrong

The same day also brought these failures. None left a machine running.

| What happened | What the plugin did |
| -- | -- |
| the upload was interrupted with Ctrl-C after 8 MB | removed the machine and deleted the job's key and files within 2 s |
| a Vast.ai host never started its container | gave up after 15 minutes; it cost 0.02 USD |
| a Vast.ai host stopped the machine ten seconds into the upload | kept trying until we stopped the job by hand; since then it gives such a machine up by itself, at the earliest 22 minutes and the time for the upload after the rental ([rule](limits.md)) |
| the image had a PyTorch too old for the card | the job ended with the error in its log after about 6 minutes, most of it upload; it cost 0.05 USD |
| the image had a Python that Modal no longer takes | Modal refused it before the job started, and the app was removed |
| RunPod had no machine left | nothing was rented, and the approval stayed valid for the next try |

Two of these are worth a habit of your own: name an image with a fixed version, and let the script fail early on a GPU check, as the [templates](job-scripts.md#start-from-a-template) do.

## What the runs do not show

- One run at each provider shows that the way works. It does not measure how often a host fails or how fast its network is.
- The training data was made up, so its accuracy means nothing. The runs prove the machine time, the files and the clean-up.
- Prices and stock change by the hour; `compare` reads them live.
- The runs started from macOS. The code is meant for Linux and Windows too, but no rented run was started from there.

More on what is not guaranteed: [limits](limits.md).
