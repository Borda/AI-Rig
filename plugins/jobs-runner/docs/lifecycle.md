# jobs-runner — the life of a job

[📖 jobs-runner README](../README.md)

What happens to a job and its machine from the quote until the machine is proven gone, and where the providers differ.

![The life of a job in eight stages, from the quote to the proof that the machine is gone, with what Modal, RunPod and Vast.ai each do their own way (animated)](../assets/images/lifecycle-arch.svg)

One job rents one machine, and that machine never outlives the job on purpose. The eight stages are the same everywhere; a provider only changes how a stage is done.

## The stages

1. **Quote and approval.** `quote` reads the price and freezes the files and commands. You approve the exact question, or an earlier session approval covers the job.
2. **Gate, record, watchdog.** Expired machines of this provider are removed first. Then the job's name is written down, and the watchdog starts. If one of these fails, nothing is rented.
3. **The machine is rented.** From here on it can bill. When the provider has no room, nothing is rented, the launch says `CAUSE=capacity`, and your approval stays valid for the next try.
4. **Your files arrive** in a new folder on the machine. If they are not whole, the job does not start.
5. **Your command runs** under the time limit you approved, with credential values redacted from its output. `wait` follows it and returns with `NEXT=retry` while it runs.
6. **Results come back.** Only the `--fetch` paths are packed, and the archive is checked against its digest here.
7. **The machine is removed**, by the waiting call or by the watchdog.
8. **The removal is proven.** `RELEASE=verified` means that the provider's own listing no longer shows the machine. Until then the record stays open and the removal is tried again.

## What each provider does its own way

RunPod and Vast.ai work almost alike. Modal differs most, because it runs a Function and not a whole machine.

| Stage | Modal | RunPod | Vast.ai |
| -- | -- | -- | -- |
| Limit on spending | `--cap-usd`, billed afterwards | prepaid balance | prepaid balance |
| What is rented | a detached app with one Function | one pod | one marketplace instance |
| When no machine is free | the launch does not say so; the job still ends at its deadline | the launch ends with `CAUSE=capacity` | the next offer within the approved price is tried |
| Files to the machine | with the call, up to 20 MiB | in the start command, or over SSH up to 2 GiB | in the start command, or over SSH up to 2 GiB |
| After your command | the Function ends | the pod stays and bills until it is removed | the instance stays and bills until it is removed |
| A further experiment on the same machine | `--keep-warm` | no | no |
| Results | in the job's output | in the output, or over SSH up to 2 GiB | in the output, or over SSH up to 2 GiB |
| Removal | the app is stopped | the pod is deleted | the instance is destroyed |
| With your computer off | cancelled at the Function's timeout | a started pod tries to remove itself at the deadline | a started instance tries to destroy itself at the deadline |

All sizes: [limits](limits.md#sizes). What removes a machine when something fails: [teardown and state](cleanup-and-state.md#how-nothing-gets-left-behind).

## What protects your keys and files on the way

| Stage | What the plugin does |
| -- | -- |
| Quote | refuses a command that holds the value of a credential variable; keeps known credential files here; the question says what is left out |
| Approval | sends private files to RunPod or Vast.ai only when you approve that, or say that they are not private |
| Files to the machine | over SSH, a key made for this one job can only copy the job's files, and a machine with another host key is not talked to |
| Your command | shows the values of credential variables on the machine as `[REDACTED]` in the output |
| Results | does not send back a file that holds such a value, nor a link; checks the archive against its digest |
| Removal | deletes the job's one-time key and the files on their way once the removal is proven |

These stops catch mistakes. They do not hide your files from whoever runs the machine, and a secret under a name of its own is not recognised: [what may leave this machine](approval-and-cost.md#what-may-leave-this-machine).

## How long a machine may live

The deadline is fixed at the launch and is part of the machine's name, `airig-<deadline>-<random>`. It adds up from:

- 10 minutes to start,
- the `--timeout` you approved,
- with files over SSH: the time to send them and the time to bring results back, both named in the question.

A job that ends earlier is removed earlier. These also end it before the deadline:

- **No container after 15 minutes**, on RunPod and Vast.ai. The job is given up as `never-started`. When a container came but the files over SSH never all arrived, that takes 22 minutes plus the time for sending, and it needs proof that they are missing.
- **Nobody waits.** With `--idle-stop`, the watchdog ends a job no call has waited on for that long.
- **Results stand still.** A copy over SSH that brings nothing for 5 minutes is given up.

## What the record says

`jobs-runner status` lists each open job with its state:

| State | Meaning |
| -- | -- |
| `creating` | the name is written down; the provider may be making the machine |
| `running` | the machine is rented; it may still be starting, copying or working |
| `stopping` | a removal has begun |
| `create-unknown` | the create failed without a clear answer, so a machine may still appear; it is looked for again after about 5 minutes |
| `unreleased` | a removal is not proven; it is tried again every minute |

While files go over SSH, `wait` also shows `TRANSFER=`: `waiting`, `uploading`, `ready` (all files are there), `fetching`, `fetched` or `failed`.

The record closes with how the job ended:

| End | Meaning |
| -- | -- |
| `done` | your command returned 0 |
| `failed` | it returned another status, or the machine ended without saying one |
| `timeout` | the time limit ended it |
| `expired`, `swept` | the deadline passed; `swept` when a later sweep found it |
| `abandoned` | no call waited for the `--idle-stop` time |
| `never-started` | no container came, or the files never arrived |
| `lost` | the provider stopped listing the machine while the job ran |
| `interrupted` | Ctrl-C or a termination signal |
| `stopped`, `removed`, `session-ended` | `stop`, `remove` or `cleanup`, or the end of the agent session |
| `create-failed` | the create failed, or the new machine was refused, for example for its price |
| `create-refused`, `not-asked` | nothing was rented |

A result that was read before the machine went is kept and shown by the next `wait`, whatever ended the job.

`launch` and `wait` end with exit status 0 only when your command returned 0 and every file you asked for is here. A run whose files are missing, damaged or held back ends with status 1, and `EXIT=` still shows your command's own status.

## One run, command by command

The launch and wait side, with every refusal: [the run diagram](cleanup-and-state.md#how-nothing-gets-left-behind). The commands and their output: [from question to checkpoint](showcase.md#from-question-to-checkpoint).
