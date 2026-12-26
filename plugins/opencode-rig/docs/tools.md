# OpenCode Rig — tools

[📖 OpenCode Rig README](../README.md)

The twelve tools the workflows call for you, what each one records, and how declared scripts keep ad-hoc code reviewable. You rarely call one by hand; this page tells you what to expect in the evidence.

| At a glance |  |
| -- | -- |
| Use when | You read a run's evidence or write a workflow that calls a tool |
| Related | [Workflows](workflows.md) · [Evidence and artifacts](evidence-and-artifacts.md) · [Delegation and agents](delegation-and-agents.md) |

______________________________________________________________________

## Tools

The workflows call these tools for you, so you rarely need to invoke one by hand. They're listed here so you know what each one records.

| Tool | Purpose |
| -- | -- |
| `rig_evidence` | Start, inspect, record, refresh, and finalize an evidence run. Binds scope bytes, paths, plan digests, and reviewer evidence. |
| `rig_gate` | Detect and run configured gates, store receipts and logs, and report failures by gate id. |
| `rig_findings` | Write or read a validated findings inventory with severity, coverage, and bucket accounting. |
| `rig_loop` | Drive the append-only adversarial loop on a `rig-challenge` or `rig-implement` run: baseline, assessed rounds, cumulative progress, findings open for a third round or longer across linked runs, and a validated stop reason. |
| `rig_git_grant` | Read, record, or revoke the local Git approval grant after an explicit user decision. |
| `rig_dispatch` | Run one bounded role in a child session when native `rig-*` subagents are unavailable. |
| `rig_delegation` | Delegate one bounded task to a roster model and record it in the local ledger (actions below the table). |
| `rig_doctor` | Check plugin load, versions, agents, grant, ignore rules, gates, and stale runs; `action: "assets"` curates cards, and explicitly confirmed `action: "clean"` removes stale runs. |
| `rig_script` | Run a declared script file with a fixed interpreter and a receipt: source class, digest, argv, exit code, stream digests and a redacted tail. |
| `rig_trust` | Read or record the per-commit trust decision that allows a forked pull request's verification on the host; the record expires and is never a general allow. |
| `rig_sandbox` | Run a forked pull request's verification in a container: copied worktree, pinned image, network off by default, and a receipt with image, command, exit and log. |
| `rig_review_prepare` | Prepare a pull request review in one consent: create the host temp root, fetch into a new `refs/rig-review/pr-<n>-<sha12>` or reuse a verified fetch, verify that SHA, and add a detached worktree under the temp root. |

`rig_delegation` actions:

- `delegate` returns the compact acceptance envelope.
- `outcome` corrects a recorded result.
- `status` summarizes the ledger.
- `calibrate` proposes roster changes without applying them.

For `rig_review_prepare`, every path and command is plugin-generated and literal; it returns the worktree, ref and verified SHA.

All twelve tools are registered under their full names; there is no namespace to remember. Calls are only accepted for an active or explicitly named run, and mutating calls validate their input before writing anything.

### Example: code-review findings

Reviews assess material improvement claims against revision-bound tests or measurements, distinguish supplied evidence from independent reproduction, and treat unresolved shared-hardware noise as inconclusive rather than proof of a gain or regression.

```text
rig_evidence action=start skill=code-review paths=["src"]
# ... dispatch rig-auditor for correctness (and others) ...
rig_findings action=write axes=["correctness"] coverage=["src/a.ts"] reviewer="rig-auditor" findings=[...]
rig_evidence action=finalize
```

`correctness` is mandatory for `code-review`. Within the existing cap, changelog or migration guide changes prioritize `docs`, CI workflow changes prioritize `security`, and performance or memory claims prioritize `performance`. The review names the gaps behind its confidence and what would close them. Use `aspects` as an alias for `axes` if preferred.

### Declared scripts

When a workflow needs ad-hoc code, it writes a file and runs it through `rig_script` instead of an inline `-c` or heredoc body.

The source class names the root:

- `run` is a regular file under a run's `scripts/` directory (a bare probe name, a `scripts/`-prefixed name, or the project-relative path all work; a session without an active run can use the project-relative path under the artifact runs root),
- `project` is a file under the checkout's `scripts/`, `bin/` or `tools/`,
- and `plugin` is a shipped helper under the installed package's `bin/` whose SHA-256 matches the listing.

The tool:

- resolves the real path (a symlink escape is refused),
- caps the file at 256 KiB,
- runs `interpreter <path> ...argv` in the project root with a small positive environment allowlist (`PATH`, `HOME`/`USERPROFILE`, temp, locale and Windows essentials; no `PYTEST_ADDOPTS`-style overrides) and a bounded process tree,
- and writes a log plus a receipt with the source class, digest, argv, exit code, stream digests and a redacted tail.

> [!WARNING]
>
> It proves what ran, not that it is safe: a script can use the network.

Inline bodies, a script outside those roots, a modified plugin helper, and an interpreter outside the fixed set are refused.
