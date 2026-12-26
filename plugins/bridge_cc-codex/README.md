# 🌉 bridge_CC-Codex — Claude Code ↔ Codex

If you use both Claude Code and OpenAI Codex, `bridge_CC-Codex` lets each one ask the other for help: bounded implementation, advice, and review requests. Its normalized plugin identifier is `bridge`.

It is one repository with two independently installable host integrations: the Claude Code half calls the `codex` CLI, and the Codex half calls Claude through the bridge's host-launched MCP server.

| At a glance  |                                                                                                                                                                                                                                              |
| ------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| What it does | Hands bounded `implement`, `advise` and `review` requests between Claude Code and Codex.                                                                                                                                                     |
| Runs in      | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins) [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference) |
| Requires     | Claude Code CLI 2.1.227 or newer, Codex CLI 0.148.0 or newer, and Python 3.10 or newer.                                                                                                                                                      |

You don't need both halves: the bridge is useful with either host integration installed, and it has no dependency on another plugin from this repository. Existing-plugin replacement and consumer migration are deliberately outside this standalone package.

> [!TIP]
>
> Contributing or want internals? See [Development and release verification](docs/development.md) and [Security and privacy](docs/security.md).

> [!NOTE]
>
> Claude- and Codex-side setup skills provide an approval-bound lifecycle for safe configuration and repair while retaining full caller-input, workspace/session authority, recursion, asynchronous lifecycle, envelope/transcript, and approval boundaries.

<a id="-quick-start"></a>

## ⏱️ Quick start: ask Codex from Claude Code

There are two self-contained paths, one per direction, so you can start from the host you already work in. Follow only that one; each installs just that host's half and uses the other CLI as the peer it calls.

**Prerequisites.** Claude Code CLI 2.1.227 or newer, Codex CLI 0.148.0 or newer (signed in with `codex login`), and Python 3.10 or newer. `/bridge:setup` refuses older CLI versions.

**Step 1 — install.** In a terminal:

```bash
claude --version                              # 2.1.227 or newer
codex --version                               # 0.148.0 or newer
codex login                                   # sign in to Codex
claude plugin marketplace add Borda/AI-Rig
claude plugin install bridge@borda-ai-rig
cd path/to/your/project
claude                                        # a fresh session loads the plugin
```

**Step 2 — ask.** Then, inside Claude Code, approve the bridge command if asked:

```text
/bridge:advise "What does this project do? Name the files you read."
```

**Step 3 — read the reply.** The reply is a [compact result](#-what-it-provides) with `status`, `verdict` and `findings`. Consent: the call sends your question and project context to Codex under your account; see [privacy and security boundaries](#-privacy-and-security-boundaries). Sample real results: [review](../../docs/gallery/bridge-review.md) and [advise](../../docs/gallery/bridge-advise.md).

To inspect without changing anything, run `/bridge:setup action=check`. Plain `/bridge:setup` runs the full approval-bound lifecycle; see [Claude Code](docs/claude-code.md#-install-for-claude-code).

<a id="-after-installation"></a>

## 🚀 Quick start: ask Claude Code from Codex

A separate path for working in Codex. It does not need the Claude Code half installed, only the `claude` CLI as the peer.

**Prerequisites.** Codex CLI 0.148.0 or newer, the Claude Code CLI 2.1.227 or newer available as `claude` on `PATH` and authenticated, and a `python` on `PATH` reporting Python 3.10 or newer (the bridge MCP server needs it).

**Step 1 — install.** In a terminal, then start a fresh Codex session in your project:

```bash
codex plugin marketplace add Borda/AI-Rig
codex plugin add bridge@borda-ai-rig
```

If Codex asks you to trust the MCP content, review the displayed command first.

**Step 2 — consent and setup.** Run `$bridge:setup` once. It checks the [Claude provider consent](rules/provider-consent.md) and asks you to run `bin/bridge_consent.py grant` in your own terminal; the approval covers task-relevant private code Claude reads in confirmed projects, and installation alone grants nothing. Token-based approval, revocation and scripted installs: [Operations](docs/operations.md#configure-repository-transfer-consent-once).

**Step 3 — ask.** Codex asks you to confirm the project folder (workspace binding), then:

```text
$bridge:advise "What does this project do? Name the files you read."
```

The reply is the same compact result as above. How Codex asks you questions: [Codex](docs/codex.md#how-codex-asks-questions).

A good way to start small: run the read-only `advise` call above first, since it edits nothing. Once that feels comfortable, try `review`, and reach for `implement` when you want the peer to change files. Keep what helps and adjust the rest.

**📋 Contents**

- [Quick start: ask Codex from Claude Code](#-quick-start)
- [Quick start: ask Claude Code from Codex](#-after-installation)
- [What it provides](#-what-it-provides)
- [Requirements](#-requirements)
- [Documentation](#-documentation)
- [Privacy and security boundaries](#-privacy-and-security-boundaries)
- [Updating, uninstalling, and human-owned gates](#-updating-uninstalling-and-human-owned-gates)
- [Related articles](#-related-articles)
- [Maintainer documentation](#-maintainer-documentation)
- [License and attribution](#-license-and-attribution)

<a id="-what-it-provides"></a>

## 🎯 What it provides

The two hosts expose the same three bridge request operations and an approval-bound setup lifecycle:

| Operation   | Purpose                                                                    | Default access                                                                                         |
| ----------- | -------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| `implement` | Complete a bounded change and report the resulting files and limits.       | Write-capable (`workspace-write` for Codex, `acceptEdits` for Claude).                                 |
| `advise`    | Answer a focused question without editing files.                           | Read-only.                                                                                             |
| `review`    | Perform an adversarial review of the current diff or supplied artifact.    | Read-only.                                                                                             |
| `setup`     | Inspect, configure, repair, authenticate, and verify one bridge direction. | Safe inspection/configuration by default; authentication and live inference require separate approval. |

### Model and effort

Every bridge request call carries a model and reasoning-effort selection:

- An omitted `model` uses the target CLI's configured host default; the envelope records `model: "host-default"`.
- An omitted skill effort is classified from the complete task using the shipped effort policy.
  - Direct CLI or MCP calls that bypass a skill use `medium`.
- Supported effort aliases are normalized before dispatch, invalid values are blocked, and an explicitly supplied supported-effort list may cause one recorded downgrade.

### Budget and depth

Every call also carries a soft wall-clock budget and a recursion `depth`:

- The budget is announced to the callee, which is asked to return a useful partial result with `remaining` and `blockers` instead of waiting indefinitely.
- The bridge enforces a hard cutoff at 1.2 times the soft budget.
- A depth of one or greater is refused, so a Claude → Codex → Claude loop cannot continue.

### Result envelope

Results are compact envelopes rather than transcripts:

- The public envelope carries decision-critical `status`, `verdict`, `findings`, `files_touched`, `remaining`, and `blockers`.
  - It adds observed harness metadata such as model, effort, cost, duration, depth, `run_id`, and a session identifier when applicable.
- It also says how far the result can be trusted:
  - The peer names each limit as a `(-0.NN) <limit>` line in `confidence_gaps`, and the bridge derives `confidence` as 1.00 minus those deductions for a `complete` result.
  - Otherwise `confidence` is `null` and `confidence_null_reason` names the cause from a closed set (quota, rate limit, capacity, timeout, output limit, refusal, unavailable or failed peer, empty or incomplete result, cancellation, invalid request, unscored, or not recorded); see [`envelope.md`](rules/envelope.md) §Confidence.
- Single-call envelopes validate the confidence fields against the status and deductions.
  - For a Codex peer, the final completed agent message supplies the result. If it has no usable result, the bridge reports `empty-result`.
- Required result fields and string/list types are checked without presentation item-count or string-length limits; actual child-record, output-capture, and transcript byte limits still apply.
- Incomplete work and blockers must stay in those public fields; transcript-only `details` hold additional evidence and never hide required work.
- The envelope carries workspace-relative `transcript_path` and, for faults, an `incident` path; open the referenced JSON file and inspect its `fault` member only when the compact result needs investigation.
- Detached calls return their job identifier separately.

> The model-authored core is validated separately from harness metadata; model output cannot claim observed cost, timing, process, or correlation fields.

### Skills and contract rules

Every skill and shipped rule is listed here; each links to its own file.

| Skill                                          | Host        | Purpose                                                         |
| ---------------------------------------------- | ----------- | --------------------------------------------------------------- |
| [`/bridge:implement`](claude-skills/implement) | Claude Code | Bounded write-capable change by Codex; supports `--background`. |
| [`/bridge:advise`](claude-skills/advise)       | Claude Code | Read-only answer from Codex.                                    |
| [`/bridge:review`](claude-skills/review)       | Claude Code | Read-only adversarial review by Codex.                          |
| [`/bridge:setup`](claude-skills/setup)         | Claude Code | Approval-bound check, configure, repair, authenticate, verify.  |
| [`/bridge:status`](claude-skills/status)       | Claude Code | Inspect a detached `implement` job.                             |
| [`/bridge:result`](claude-skills/result)       | Claude Code | Read a detached job's result.                                   |
| [`/bridge:cancel`](claude-skills/cancel)       | Claude Code | Cancel a detached job.                                          |
| [`$bridge:implement`](codex-skills/implement)  | Codex       | Bounded write-capable change by Claude Code.                    |
| [`$bridge:advise`](codex-skills/advise)        | Codex       | Read-only answer from Claude Code.                              |
| [`$bridge:review`](codex-skills/review)        | Codex       | Read-only adversarial review by Claude Code.                    |
| [`$bridge:setup`](codex-skills/setup)          | Codex       | Approval-bound setup lifecycle for the peer.                    |

| Rule                                                                   | Covers                                                                                                         |
| ---------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| [`envelope.md`](rules/envelope.md)                                     | Result envelope: model-authored core, harness metadata, and the derived confidence with its reason codes.      |
| [`escalation-policy.md`](rules/escalation-policy.md)                   | Effort and timeout policy.                                                                                     |
| [`prompting.md`](rules/prompting.md)                                   | Neutral task prompting and budget preamble.                                                                    |
| [`recursion-guard.md`](rules/recursion-guard.md)                       | Depth and `run_id` propagation.                                                                                |
| [`self-healing.md`](rules/self-healing.md)                             | Bounded self-healing; no write-timeout retries.                                                                |
| [`provider-consent.md`](rules/provider-consent.md)                     | Claude provider consent.                                                                                       |
| [`claude-transfer-policy.txt`](rules/claude-transfer-policy.txt)       | Exact approved consent block (v2).                                                                             |
| [`claude-transfer-policy-v1.txt`](rules/claude-transfer-policy-v1.txt) | Superseded v1 block, recognised and reported as outdated until the operator grants again.                      |
| [`codex-user-questions.md`](rules/codex-user-questions.md)             | Codex question routing; details in [`codex-user-questions-details.md`](rules/codex-user-questions-details.md). |
| [`cli-baseline.json`](rules/cli-baseline.json)                         | Verified host CLI surface baseline.                                                                            |

<a id="-requirements"></a>

## ✅ Requirements

- Claude Code with plugin support for the Claude half.
- OpenAI Codex CLI for Claude → Codex calls, available as `codex` on `PATH` and authenticated for the requested model.
- Claude Code CLI for Codex → Claude calls, available as `claude` on `PATH` and authenticated for the requested model.
- A `python` executable on `PATH` that reports Python 3.10 or newer for the bridge's Python entry points; the same launcher is used on POSIX and Windows.
  - The plugin's `bin/python` and native Windows `bin/python.cmd` probe candidates for Python 3.10+ before running Claude Code shell workloads once, preserving an eligible system `python`.
  - The direct MCP command still requires Python 3.10+ available as `python` on the host search path. Codex Rig sync validates this prerequisite without installing a global interpreter shim, and a missing eligible runtime keeps the affected interaction unresolved.
- A writable project-local `.temp/bridge/` directory for bridge state and transcripts.
- A writable platform user-state directory for the host-held approval-integrity key, one-use approval receipts, per-target mutation locks, and sanitized setup records; setup never stores provider credentials or raw login output there.

The setup skill can orchestrate verified native plugin/configuration operations and one closed repair per fault after an exact plan approval.

> [!IMPORTANT]
>
> It never installs runtimes, replaces the current host invocation surface, reads credentials, or grants permissions.
>
> Provider-owned authentication and live inference retain separate approvals and terminal/network boundaries. The Codex-side MCP server is host-launched outside the model's sandbox so it can reach the Claude CLI's normal authentication path; a Claude CLI that is not logged in remains a reported setup/authentication failure.

<a id="-documentation"></a>

## 📚 Documentation

Detail lives in `docs/` beside the plugin, so it ships with the install and is published on the documentation site.

| Page                                                   | Covers                                 |
| ------------------------------------------------------ | -------------------------------------- |
| [set up the bridge](docs/setup.md)                     | Setup, consent, MCP requirement        |
| [Claude Code](docs/claude-code.md)                     | Install and use from Claude Code       |
| [Codex](docs/codex.md)                                 | Install and use from Codex             |
| [model, effort, budget and depth](docs/budgets.md)     | Model, effort, budgets, depth          |
| [results and artifacts](docs/results-and-artifacts.md) | Result envelope, confidence, artifacts |

Existing deeper guides: [Development and release verification](docs/development.md), [Operations and troubleshooting](docs/operations.md), [Security and privacy](docs/security.md).

<a id="-privacy-and-security-boundaries"></a>

## 🔒 Privacy and security boundaries

The bridge sends the task text and the selected project context to the provider CLI named by the direction of the call. Provider billing, retention, account access, and model availability remain governed by the provider and your host configuration. The bridge does not upload artifacts to a separate service or persist credentials.

Safety boundaries:

- Use `advise` and `review` for read-only work.
- A review's confidence gaps or unavailable checks are factual limits, not authority for another review; an out-of-scope pass requires one explicit user decision naming its gap, expected evidence/output, and stop condition.
- `implement` can modify the current worktree under the host's normal permission policy.
- Setup configuration and repair are state-changing operations bound to an exact approval digest.
- Authentication failures, permission denials, unsupported models, and unknown faults are surfaced as structured results or incidents.
- Provider login output is never captured, and rollback never touches credentials.
- The peer child receives an allowlisted environment, not the caller's: base process keys, provider authentication keys, and on Windows the interpreter start-up keys.
  - Unrelated API keys, cloud credentials, and the session's inter-agent messaging variables are dropped.
  - A host whose proxy or enterprise provider path needs more names them in `BRIDGE_CHILD_ENV_EXTRA` (comma-separated).
- Timeout and cancellation give POSIX peer groups a two-second cooperative grace, then force termination of any members left; Windows invokes `taskkill /T /F`.
  - Native Windows reparse and tree behavior still require native-host verification.
  - A failed output drain returns a non-retrying blocked result rather than timeout or cancellation unless output-limit was already observed.

Network access:

> [!WARNING]
>
> ! BREAKING — unless the caller opts in with `--network github-read`, every Codex invocation pins `sandbox_workspace_write.network_access=false`, so an `implement` task that installed a dependency, refreshed a lockfile, or ran a network-touching hook now fails inside the sandbox.
>
> Every Codex invocation also passes `web_search="disabled"`, because Codex's hosted web search runs on the provider side and the sandbox network pin does not cover it. The control is Codex-side only; the Claude child is constrained by permission mode instead.

`--network github-read` is an opt-in per call; the default stays `none`, and the Claude peer refuses it:

- It swaps that pin for a profile that allows GET, HEAD and OPTIONS to `api.github.com` only, and keeps `.git`, `.codex` and `.agents` at the workspace root read-only.
- It relies on Codex's experimental `network_proxy` feature (an unknown profile key is silently ignored by Codex, so re-check after upgrades).
- A GET can still carry workspace content in its URL, so prefer fetching GitHub data yourself and passing it in the task file.
- Each opted-in call first proves the limits with a sandbox preflight (a few requests to `api.github.com` and `example.com`) and is refused if any fails.
- The opt-in is refused outside macOS until enforcement there is verified. See `docs/security.md`.

> [!IMPORTANT]
>
> The bridge never bypasses host permission prompts, invents a credential, retries a write-capable timeout, or silently replaces a requested effort tier.

<a id="-updating-uninstalling-and-human-owned-gates"></a>

## ⬆️ Updating, uninstalling, and human-owned gates

- Update the marketplace snapshot through the host's normal plugin manager, then restart the host session.
- Uninstalling one half does not remove the other half or alter host credentials.
- Remote publication, marketplace refresh, provider login, MCP trust approval, and any permission escalation remain human-owned operations.
- The bridge's checked-in manifests and host baseline describe the CLI surface it was verified against. If setup reports missing or changed flags, upgrade the host or use a bridge release that supports the installed host; do not patch the baseline at runtime.
- Ordinary `make sync-*` runs invoke only the direct static doctor with explicit read-only semantics; they never invoke a setup skill, model, approval token, authentication, repair, restart, or provider call.
- After source changes, run the local verification commands in [Development and release verification](docs/development.md#local-checks): the focused plugin test suite, the whitespace check, and the disposable install-shaped package build and validation, with both Linux/macOS and native Windows PowerShell variants.

Run `action=verify-live ... live=required` only after explicitly accepting the separate provider call and its cost. A live setup probe verifies one selected path at that moment; it is diagnostic evidence, not proof that a future task will succeed. This documentation does not claim that either host is currently authenticated or live-verified.

<a id="-related-articles"></a>

## 📝 Related articles

- [Peers, Not Rivals: A Two-Way Street Between Claude Code and Codex](https://levelup.gitconnected.com/peers-not-rivals-a-two-way-street-between-claude-code-and-codex-9efcd04e13e4) (Level Up Coding, Sep 2026): a bridge between the two biggest coding harnesses on a local machine, covering transport layers, authentication, and bidirectional workflow sharing.

<a id="-maintainer-documentation"></a>

## 📚 Maintainer documentation

- [Architecture and transport](assets/images/bridge-architecture.svg) shows the Claude Code and Codex hosts as mirrored planes, with the user's skills on top and each host's own engine at the bottom, plus process boundaries, permissions, and exactly where MCP is required; the [request lifecycle](assets/images/bridge-request-arch.svg) diagrams one call's gates, retries, result envelope and detached-job states.
- [Security and privacy](docs/security.md) defines authority, data flow, artifacts, result integrity, recovery, and cancellation boundaries.
- [Operations and troubleshooting](docs/operations.md) covers prerequisites, diagnosis, foreground calls, detached jobs, common failures, and artifact inspection.
- [Development and release verification](docs/development.md) records the package layout, local gates, installed-shape validation, and release responsibilities.

<a id="-license-and-attribution"></a>

## 📄 License and attribution

This plugin is distributed under the Apache License, Version 2.0; see [LICENSE](LICENSE). Repository attribution is in [NOTICE](NOTICE). The bridge's implementation is maintained as a self-contained package and does not require a sibling plugin.

### Offline usage accounting

[`bin/bridge_usage.py`](bin/bridge_usage.py) reads explicitly selected project stores without provider calls or writes: `python "$BRIDGE_PLUGIN_ROOT/bin/bridge_usage.py" --workspace /absolute/project` (replace the variable with the installed plugin root).

- Repeat `--workspace` to consolidate projects.
- The `retained_history_only` diagnostic reports retained and unavailable report counts per workspace. Likely expiry is an estimate based on age or position across retained segments. Missing recent reports and conflicting identities stay visible.
- Output separates version/model cohorts, partial outcomes, observed attempt usage, unknown spend and evidence gaps; it does not score provider quality or fabricate historical metadata.
- Add `--calls` to list each call’s start and end times, message sizes, attempts, applied effort and missing fields. Compare first attempts only when `first_attempt_effort` and `plugin_version` are known and match across calls.

See [offline usage audit](docs/operations.md#offline-usage-audit).

Private accounting records retain ordered executed attempts, provider-reported model identities, the plugin version and a cached runtime-file digest. Public envelopes retain final-attempt usage.

Both host skill sets now require bounded task scope and parent-prepared verification dependencies when needed, reusing existing evidence without expanding child permissions.
