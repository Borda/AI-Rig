# OpenCode Rig — design boundaries

[📖 OpenCode Rig README](../README.md)

What opencode-rig deliberately does not do, so you can plan around it. Each line is a documented limit rather than a defect.

| At a glance |  |
| -- | -- |
| Use when | You wonder whether a missing behaviour is a bug or a decision |
| Related | [Guardrail limits](guardrail-limits.md) · [Evidence and artifacts](evidence-and-artifacts.md) · [README](../README.md) |

______________________________________________________________________

## Design boundaries

- No DAG or wave scheduler, approval allowlist parser, native question provider, or agent-shim lifecycle. Workflows are bounded by skill contracts instead.
- The permission rules are merged at install time only. `init` writes them once and every role agent carries the shared allowlist in its frontmatter; `src/guardrails.ts` never reads the ruleset, so no session-time rule evaluation happens.
- No remote mutation, ever. `rig-release` assesses readiness and stops there.
- No invented checks. If no gate is configured, a run needs an explicit exemption and the manual check that replaces it.
- Prompt rules are not a sandbox. The permission hook is host-enforced; workflow discipline is skill-enforced.
- A reviewer's report proves review happened, not that no defect exists. Unreviewed areas stay coverage gaps.
- `code-remediate` compares each public function, class, command or option a fix changed with the merge base and the reviewed version before the gates run, or with its results before the first edit when the file already had uncommitted changes. It does not repeat that after a gate rewrites files, and any finding that asks for a changed result excuses it, also one that is not being fixed.
- A run certifies the paths it binds.
  - An edit outside the recorded scope is invisible to that run's evidence, so the handoff maps every changed path to an in-scope row instead of completing around the gap.
  - The trivial-path size report is accounting, not a security boundary: it proves what the run measured, not that the working tree contains nothing else.
- The plugin does not defend against an agent that runs arbitrary shell or scripts and then declines to record what it did.
  - The shell guard is a speed bump, the permission hook is host-enforced, and the evidence model certifies end states and recorded paths.
  - Findings of that class are documented limits, not contract defects; the review protocol in the convergence reference says how they are triaged.
- The trivial-path check inspects the owned path at start, refresh, record and gate time.
  - It is a snapshot: a symlink or directory created and removed between two calls cannot be observed, and the shell/script boundary is the real write gate.
  - A file above 4 MiB is not measured for lines and is reported as a limit.
