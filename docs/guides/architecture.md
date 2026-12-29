# AI-Rig — how the packages compose

[📖 AI-Rig README](../../README.md)

How the packages combine, which integrations are optional, and what each adds. You don't need any of this to start with one plugin; it's here for when you add a second or third.

<a id="how-the-packages-compose"></a>

## 🔗 How the packages compose

<details>
<summary><strong>Show the installed-all topology and end-to-end paths</strong></summary>

The packages remain independently installable; their boundaries are intentional when the full suite is present.

**Ownership**

- Foundry: Claude configuration, reusable rules, hooks, and specialist agents.
- Develop: validate-first Python changes.
- OSS: GitHub triage, review, and release preparation.
- Research: literature-grounded ML iteration.
- Codemap-py: unresolved Python structure for Claude and Codex.
- Codex Rig and OpenCode Rig: the host-native workflow, gate, and artifact layer for Codex and OpenCode.

**Companions**

- Claude workflows use Foundry specialists when available and follow each plugin's documented fallback or stop condition when a companion is absent.
- Develop, Research, and Codex Rig can use Codemap-py as optional structural context. A missing or stale index is reported; it never becomes a claim that no callers or tests exist.
- Network-backed paths keep authentication and approval user-owned.

**Which workflow for which job**

- New change: Develop, or Codex Rig `implement`, once scope is understood.
- GitHub issue or PR: OSS, or Codex Rig review/remediation.
- ML hypothesis: Research `topic` → `plan` → `judge` → `run` → `retro`.
- Unresolved imports, callers, coupling, or test impact: add Codemap-py only while those remain open.

**Claude–Codex handoffs** (with the optional plugins installed)

- Claude delegates a bounded mechanical task or pre-review to Codex, then inspects the local diff.
- Codex independently reviews Claude's staged or local work and leaves an artifact for the next remediation step.
- Both are local, evidence-backed; neither grants remote mutation or turns one model's result into proof.

**Daily maintainer pass**

1. `/oss:analyse vitality` or Codex Rig `assess`.
2. Review selected PRs with `/oss:review` or `$codex-rig:code-review`.
3. Reproduce and fix one high-value issue with Develop, or `investigate` → `implement`.
4. Assess readiness with `/oss:release` or `release`.

Keep scope and evidence artifacts for the next session; this is not an unattended campaign.

</details>

<a id="optional-integrations-and-add-ons"></a>

## 🔗 Optional integrations and add-ons

<details>
<summary><strong>Show supported optional capabilities and prerequisites</strong></summary>

| Capability                                                        | Adds                                                                                                                | User-owned prerequisite and boundary                                                                                                                                                                                                                                     |
| ----------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| [Codemap-py](../../plugins/codemap-py/README.md)                  | Static imports, call edges, coupling, test-impact, and integration context                                          | Install the plugin and run its scan; stale, incompatible, or missing indexes degrade to bounded source inspection.                                                                                                                                                       |
| [GitHub CLI (`gh`)](https://cli.github.com/)                      | OSS issue/PR workflows and Codex PR evidence collection                                                             | Authenticate `gh` for private or complete evidence; workflows do not install credentials or mutate remote state.                                                                                                                                                         |
| [Kaggle CLI](https://github.com/Kaggle/kaggle-cli)                | Research and Codex Rig grounded Kaggle notebook workflows                                                           | Install and authenticate the CLI; missing credentials stop the requested online grounding path.                                                                                                                                                                          |
| [Docker](https://docs.docker.com/engine/daemon/)                  | Isolated Research metric and guard execution via `--compute=docker`                                                 | A reachable Docker daemon and valid commands inside the configured image are required.                                                                                                                                                                                   |
| [colab-session](../../plugins/colab-session/README.md)            | GPU or TPU work on Google Colab when no local accelerator exists: any task or spawned agent, and Research `--colab` | Install the plugin and `uv`, then sign in once through the [Colab CLI](https://github.com/googlecolab/google-colab-cli); every upload and spend needs your approval, the plugin itself reads and sends no key, and an unavailable capability stops the explicit request. |
| [jobs-runner](../../plugins/jobs-runner/README.md)                | One bounded GPU or CPU job on Modal, RunPod or Vast.ai, and Research `--compute=jobs`                               | Install the plugin, then create an account and sign in at a provider yourself; every rental needs your approval, known credential files are never sent, and the provider bills what runs.                                                                                |
| [Claude–Codex co-review](../../plugins/bridge_cc-codex/README.md) | Optional adversarial or mechanical Codex pass from Claude workflows                                                 | Install `bridge@borda-ai-rig` and keep the `claude`/[`codex`](https://github.com/openai/codex) CLIs available; the request is never silently replaced.                                                                                                                   |
| [Foundry RTK hook](../../plugins/cc_foundry/README.md)            | Optional shell-output compression for supported Claude commands                                                     | Install/configure [RTK](https://github.com/rtk-ai/rtk) if desired; the hook is a Foundry convenience and is not a correctness or security boundary.                                                                                                                      |
| [cc-Lens](https://github.com/Arindam200/cc-lens)                  | Optional local Claude Code token, cost, and tool-use analytics                                                      | Install [cc-Lens](https://github.com/Arindam200/cc-lens) separately; it reads local Claude state and is not part of AI-Rig's workflow or correctness evidence.                                                                                                           |
| [Caveman](https://github.com/JuliusBrussee/caveman)               | Optional compressed response mode for Claude conversations                                                          | Install [Caveman](https://github.com/JuliusBrussee/caveman) separately; it changes presentation, not plugin behavior, validation, or safety guarantees.                                                                                                                  |

External add-ons are not hidden installation prerequisites. The owning plugin README is authoritative for flags, supported versions, and recovery.

RTK is an output-compression convenience for supported shell commands, not a correctness gate or a replacement for Claude's native file tools. What each host routes through it:

- **Claude**: the hook routes only `git status`.
- **Codex**: the repository policy routes only a long-form `git status` explicitly, because the current Codex path does not rewrite commands in place.
- **OpenCode**: routes nothing.

Every other command runs raw because rtk cuts or reshapes its output.

</details>

See also: [AI-Rig — what each package solves](packages.md) · [AI-Rig — practical workflow sequences](workflows.md) · [AI-Rig — artifacts, evidence and current boundaries](artifacts.md) · [AI-Rig — checkout, upgrade, removal and troubleshooting](maintenance.md)
