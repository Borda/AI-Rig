# colab-session — what you can do with it

[📖 colab-session README](../README.md)

Practical tasks, how to ask for them, what stays on your machine, and what recorded runs showed.

## Ask for the result, not for a runtime

Tell your agent what you need. The `run` skill picks the hardware, writes the question and does the rest.

| You want to | Say something like | What the plugin does |
| -- | -- | -- |
| run a notebook as it is | "Run this notebook on Colab" | runs every cell in a Jupyter kernel, within the minutes you approve, and brings the executed copy back |
| test on a real CUDA GPU | "Run these tests on a Colab T4" | uploads your commit, runs the command, reports the result |
| try code you have not committed | "Use my uncommitted changes" | sends the working tree's tracked changes, and the question says so |
| get trained weights back | "Bring back `best.pt`" | downloads the file whole, up to 2 GiB |
| do several runs in a row | "Keep the runtime for these three runs" | holds one runtime for the runs you planned, then releases it |
| work without a question for each run | answer `Approve agent session` | later runs in the same repository, on the same hardware, start unasked while they share the total you approved |
| see what you still hold | `/colab-session:status` | lists active runtimes, balance and hourly rate, and changes nothing |

A task that needs CUDA or a TPU on a machine without one gets the proposal by itself. You see one question before anything is uploaded or billed.

## What stays with you

The approved files of your repository travel to Colab, your keys do not. Each row is a stop the plugin makes by itself.

| What could go wrong | What the plugin does |
| -- | -- |
| an include is a `.env`, a `*.pem` or another credential file | refuses it, by its name or because it begins with a private key |
| an included folder holds a cloned repository | leaves its `.git` settings here, which can hold the token it was cloned with |
| your shell puts a token into the command | refuses the command and never repeats the value |
| Git tracks a file whose name looks secret | uploads it, and the question names it, so you can decline |
| a notebook asks for a key with `userdata.get` | that cell fails at once instead of waiting, and billing, for a browser |
| an agent tries to read your stored Google sign-in | the secret guard blocks the usual ways; the plugin never opens those files |

A key in a file with an ordinary name is not recognised, so these stops catch mistakes and are no guarantee. The rules in full: [keys and secrets](../README.md#keys-and-secrets).

## Recorded runs

On 2026-12-30 two runs used one approval of 60 minutes and 2 compute units, on a Colab CPU runtime.

| Run | What it did | Runtime held (min) | Asked |
| -- | -- | -- | -- |
| first | a notebook with a plot, 20 MB of weights and two attempts to read a key | 3.6 | once, answered `Approve agent session` |
| second, under another run name | one short command | 0.7 | no |

- **The key stayed home.** A made-up key stood in three variables of the helper's environment and in a file Git ignores. The notebook searched its runtime for it: no process environment and none of 34,575 files held it, and neither did any file the plugin wrote on this side.
- **The notebook came back** with its plot. Its last cell asked for a key without catching the refusal and failed as intended, and the finished cells were kept.
- **The weights came back whole.** The notebook printed their digest, and the file here has the same one.
- **The rest was counted.** Afterwards a request for the full 60 minutes was told `SESSION_LEFT=55 min, 2 units`.
- **Nothing stayed rented.** Both runs ended with `RELEASE=verified`, and the balance did not change.

The end of the first run, shortened:

```text
FETCHED=.temp/colab/<run>/logs/<job>/colab-executed/probe/nokeys.ipynb
NOTEBOOK_RESULT=probe/nokeys.ipynb status=failed cells=3/4
NOTEBOOK_ERROR=probe/nokeys.ipynb cell=4 SecretNotFoundError: colab-session sends no secrets: ROBOFLOW_API_KEY is not...
FETCHED=.temp/colab/<run>/fetch/<snapshot>/probe/best.pt
RELEASE=verified
```

## What the runs do not show

- They used a CPU runtime. A `T4` ran live with an earlier version; a TPU has not been run live.
- They were short. A lapsed sign-in, a hanging kernel and a reached unit limit are covered by tests only.
- They started from macOS. Linux is supported but has not been run live, and native Windows is refused.
- The Colab CLI keeps its own history of executed code on your machine. That folder was not searched for the key.

More on what is not proven: [known limitations](../README.md#known-limitations).
