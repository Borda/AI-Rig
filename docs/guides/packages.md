# AI-Rig — what each package solves

[📖 AI-Rig README](../../README.md)

One section per package (all ten): the problem it solves, what you get and when to pick it. If you're new here, read the headings, pick the one that matches a job you have this week, and install just that package.

## 🎯 What each plugin solves

### 🏭 Foundry: keep the agent system maintainable

Foundry addresses workflow and configuration drift. Its named agents separate architecture, implementation, testing, documentation, performance, research, and configuration review; its audit and calibration skills make routing gaps and stale instructions visible.

Install it when you want the full Claude specialist roster, as a starting setup to adapt. Companion plugins can fall back to general-purpose role prompts when Foundry is absent, but those fallbacks are less specialized.

Calibration is a synthetic instruction-quality signal, not a guarantee of production correctness. [Read the Foundry reference.](../../plugins/cc_foundry/README.md)

### 🌱 OSS: keep contributor and release work traceable

OSS turns GitHub threads and PR evidence into structured maintainer work. It can draft contributor-facing replies, but the maintainer reviews and posts them. It can prepare and audit release artifacts, but it does not change package versions, create tags, or publish releases.

GitHub-backed workflows require an authenticated `gh` CLI. Foundry, bridge_CC-Codex, and codemap-py are optional integrations. [Read the OSS reference.](../../plugins/cc_oss/README.md)

### 🛠️ Develop: prove the change before trusting the edit

Develop gives Python work a validate-first path: plan uncertain scope, require a failing demo for features, reproduce bugs before fixing them, lock behavior before refactoring, investigate before implementing, and review local Python changes across scope-selected dimensions.

The code-changing workflows assume Python 3.10+ and pytest-style project verification. They are not general migration, onboarding, or non-Python workflows. [Read the Develop reference.](../../plugins/cc_develop/README.md)

### 🔬 Research: make ML iteration reviewable

Research links literature, a measurable `program.md`, methodology review, bounded experiment campaigns, paper-to-code verification, ablations, and post-run analysis. State and reports stay in the project so another maintainer can understand what was tried.

Metrics, guards, datasets, compute, credentials, and experimental validity remain user-owned. Optional Colab, Docker, Codex, Kaggle, Foundry, and Codemap paths stop or degrade according to the specific skill contract. [Read the Research reference.](../../plugins/cc_research/README.md)

### 🗂️ Codemap-py: answer structural questions without pretending they are runtime proof

Codemap-py indexes Python imports, symbols, call edges, test relationships, and selected documentation references. Use the smallest query that resolves the open structural question; skip the tool when the edit surface is already known.

The index is static AST evidence. Dynamic dispatch, callbacks, string imports, inheritance relationships, external consumers, and test outcomes still require source inspection or execution. The dispatcher currently requires CPython `>=3.11,<3.15`; Codex receives the six skills but not Claude's optional ambient hooks. [Read the Codemap-py reference.](../../plugins/codemap-py/README.md)

### 🤖 Codex Rig: make Codex workflows comparable and auditable

Codex Rig provides investigation, development, review, remediation, research, optimization, release-readiness, management, audit, calibration, sync, and Kaggle workflows that share gate and artifact contracts. Specialist role cards can be injected into runtime blank agents when that route exists; otherwise the parent performs a disclosed inline pass.

What it does not do on its own:

- It does not claim persistent named-agent registration or silently enable network access.
- By default it changes no remote GitHub state. The one exception is publication: after a remediation run that committed in a worktree, Codex shows the exact commit, repository and PR branch and pushes only after you answer **Approve**; a changed commit needs a new approval.
- Direct plugin installation also leaves global and project instructions unchanged.

[Read the Codex Rig reference.](../../plugins/codex-rig/README.md) · [PR review and publication](../../plugins/codex-rig/docs/pr-review.md)

### ⚡ OpenCode Rig: keep OpenCode delivery evidence-first

OpenCode Rig ports the suite's evidence discipline to OpenCode without the DAG, freeze, and approval machinery. Each run binds its scope bytes, records real gate exit codes, requires a named independent reviewer, and fails closed on source drift. Plan, investigate, research, implement, review, remediate, challenge, optimize, distill, release-readiness, and doctor workflows share those contracts.

The package is TypeScript distributed through npm.

- It cannot register agents by itself: `opencode-rig init` installs eight hash-stamped role agents and refuses to overwrite one you edited.
- `rig-researcher` grades research claims against their sources; `rig-optimizer` recomputes benchmark rounds.
- `rig-creator` writes articles, user docs, decks, threads, animated SVGs, and short-video source from an approved outline.
- `rig-distill` proposes assets and instruction consolidation or pruning from recorded runs without installing or editing anything; `rig-release` drafts notes, migration steps, and contributor replies without posting.
- The permission hook escalates remote mutations, destructive operations, history rewrites, and ungranted local commits. It never downgrades a configured `ask` and never publishes anything.

[Read the OpenCode Rig reference.](../../plugins/opencode-rig/README.md)

### 🌉 Bridge: get a second model's opinion across hosts

Bridge hands bounded `implement`, `advise` and `review` requests between Claude Code and Codex, and returns a compact result with `status`, `verdict` and `findings`. It is one repository with two independently installable halves: the Claude Code half calls the `codex` CLI, and the Codex half calls Claude through a host-launched MCP server.

- **Install on the host that asks.** To ask Codex from Claude Code, install `bridge` in Claude Code, which needs Claude Code CLI 2.1.227 or newer, Codex CLI 0.148.0 or newer, Python 3.10 or newer and a `codex login`. To ask Claude from Codex, install it in Codex and run `$bridge:setup` once to record consent.
- **Account and cost.** A call sends your question and the files you name to the other provider's account, so you need an account there and the call can be billed. `/bridge:setup action=check` inspects the CLIs without credentials or changes; a plain `/bridge:setup` plans changes and asks before applying them or running a paid check.
- **Skip it** when you use only one host or have no account with the other provider. Reading the [recorded review](../gallery/bridge-review.md), the [advice example](../gallery/bridge-advise.md) and the [observed costs](../gallery/cost-envelopes.md) sends nothing.

[Read the Bridge reference.](../../plugins/bridge_cc-codex/README.md#-quick-start)

### ☁️ Colab Session: borrow a GPU or TPU you do not have

Colab Session runs a task on Google Colab when it needs a CUDA GPU or a TPU that the machine lacks, without a browser. It checks that Colab is usable, asks before anything is billed, uploads the code, runs the job, downloads the result and reports whether the runtime was released.

- **Good for.** Running a whole notebook as it is, training on a GPU and getting the weights back up to 2 GiB, or several runs under one session approval that share its minutes and units. [Tasks and recorded runs](../../plugins/colab-session/docs/showcase.md).
- **Install on either host** (Claude Code or Codex), then run `/colab-session:setup` (Codex: `$colab-session:setup`) once per machine. It needs `uv` and a Google account sign-in; Linux and macOS are supported, native Windows is refused.
- **Account and cost.** A free Google account works as best effort; paid compute units unlock larger GPUs. Nothing is uploaded or billed until you answer the approval question that shows the hardware, balance, rate and files.
- **Keys stay with you.** The plugin itself reads and sends none, and it refuses a command in which it recognises one and an include with a credential file. [What stops a leak, and what does not](../../plugins/colab-session/README.md#keys-and-secrets).
- **Skip it** when the machine already has a CUDA GPU or the job needs none. Apple MPS and ROCm do not count as CUDA, and a CPU runtime is used only when you ask for one.

[Read the Colab Session reference.](../../plugins/colab-session/README.md)

See also: [AI-Rig — practical workflow sequences](workflows.md) · [AI-Rig — how the packages compose](architecture.md) · [AI-Rig — artifacts, evidence and current boundaries](artifacts.md) · [AI-Rig — checkout, upgrade, removal and troubleshooting](maintenance.md)

### 🧮 jobs-runner: run one job on rented compute

jobs-runner runs one bounded GPU or CPU job on Modal, RunPod or Vast.ai from your own machine. It compares the providers, asks you before anything is rented, runs your bash command, saves its output and removes what it rented.

- **Good for.** Training or testing on the code and data on your disk, uncommitted files included, and getting a checkpoint of up to 2 GiB back from RunPod or Vast.ai. [Tasks and recorded runs](../../plugins/jobs-runner/docs/showcase.md).
- **Choosing a machine.** `compare` lists live prices, stock and speed scores beside your balances and rents nothing.
- **Account and cost.** You need your own account with at least one provider, and that provider bills what runs. Create keys and sign in yourself, in your own terminal; your agent never needs to see a key.
- **Keys and private files.** Known credential files never go to a rented machine, values of credential variables are redacted from a job's output, and private code goes to RunPod or Vast.ai only with your approval. [What stops a leak, and what does not](../../plugins/jobs-runner/README.md#keys-and-secrets).
- **Needs.** [uv](https://docs.astral.sh/uv/getting-started/installation/) for Modal and Vast.ai, `runpodctl` for RunPod, Python 3.10 or newer, and Node.js for the session hooks and the secret guard. `/jobs-runner:setup` names what is missing.
- **Before you close the machine.** Ending a session only starts removal as a background attempt, so run `status`; `cleanup` removes everything the plugin rented.
- **Skip it** when you want a held runtime on Google Colab; use Colab Session.

[Read the jobs-runner reference.](../../plugins/jobs-runner/README.md)
