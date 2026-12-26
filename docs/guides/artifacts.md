# AI-Rig — artifacts, evidence and current boundaries

[📖 AI-Rig README](../../README.md)

The files workflows leave behind as evidence and the current limits of the setup. The files help you check the work, and the limits tell you plainly what to verify yourself.

## 📊 Artifacts and evidence

<details>
<summary><strong>Show where workflows write state and how to read it</strong></summary>

| Package      | Where it writes                                                                                                 |
| ------------ | --------------------------------------------------------------------------------------------------------------- |
| Codex Rig    | `.reports/codex/<skill>/<timestamp>/`: validated `result.json`, gate records/logs, skill-specific evidence      |
| Research     | Run state in `.experiments/`; final reports in `.reports/research/`                                             |
| Codemap-py   | Local index in `.cache/codemap/`; query results carry freshness, coverage, truncation, and blind-spot metadata  |
| OpenCode Rig | `.opencode-rig/runs/<skill>/<run-id>/`: `run.json`, gate receipts/logs, findings inventory, loop ledger, report |

Artifacts are reviewable evidence, not authority. Read the commands, source, tests, gate status, confidence, and unresolved limits before accepting consequential work. Generated state is project-local; follow the owning plugin's retention and cleanup guidance before deleting or automating it.

</details>

## 🧭 Current boundaries

- AI-Rig makes process and evidence visible; it does not make model output correct by construction. Review diffs, commands, reports, and confidence limits before accepting consequential work.
- Every package is independently installable. Cross-plugin features are capability-gated and must degrade or stop explicitly when the optional dependency is absent.
- Network-backed workflows depend on user-managed authentication and runtime approval. The plugins do not install credentials or silently broaden network access.
- Release workflows prepare and assess local artifacts. Remote publication, pushes, comments, merges, tags, and package uploads remain human-owned unless a future workflow explicitly documents a different contract.
- Generated reports, plans, and experiment state are project-local. Read the owning plugin's artifact and cleanup sections before automating retention.
- Platform support is capability-specific. Core workflows target Windows, macOS, and Linux, with these narrower contracts:
    - Codex Rig's authenticated legacy-shim cleanup remains POSIX-only.
    - Codemap's `--timeout` flag has a portable supervisor path where `SIGALRM` is missing, proven on macOS and Linux; Windows stays unproven until CI observes it.
- OpenCode Rig is an npm package for OpenCode `2.1.0+` on Node `20+`.
    - It registers tools, skills, and four hooks (permission evaluation, tool journaling before and after, and session context).
    - Role agents exist only after `opencode-rig init`, and its Git grant covers plain local commits only.
- Possible future work is described as an opportunity, not a roadmap promise. The shipped source and tests define the current contract.

See also: [AI-Rig — what each package solves](packages.md) · [AI-Rig — practical workflow sequences](workflows.md) · [AI-Rig — how the packages compose](architecture.md) · [AI-Rig — checkout, upgrade, removal and troubleshooting](maintenance.md)
