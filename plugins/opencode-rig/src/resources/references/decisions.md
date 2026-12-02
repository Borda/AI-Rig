# Decision selectors

> The OpenCode `question` tool asks every plugin workflow decision. This reference defines the host shape, the literal answers, and the fallback when the tool is unavailable; each decision row is owned by the skills named in it.

## Host shape

`question` takes one `questions` array and returns one answer per entry:

```ts
question({
  questions: [
    {
      question: "Complete question",
      header: "Very short label", // at most 30 characters
      options: [{ label: "Recommended choice", description: "Why this choice" }],
      multiple: false,
    },
  ],
})
```

- `question` is the complete question, and `header` is a very short label of at most 30 characters.
- Each `label` is 1–5 words, and its `description` explains the choice.
- `multiple` is optional; omit it for a single answer.
- Ask one question entry per call with two to six options. Put the recommended option first and append `(Recommended)` to its label.
- The host adds a **Type your own answer** option itself. Never add a separate free-text option.
- The tool returns the selected label(s) for each question plus any typed answer.
- `question` has no `confirm` parameter and no refusal behavior. The owning tool or the leader's comparison enforces an accepted decision, never `question`.

## Decisions

| Decision | Owner skill | Literal answer | Selector options |
| -- | -- | -- | -- |
| `pr-trust` | `code-review` | `Trust this PR` | `Trust this PR (Recommended)`, `Sandbox it`, `Skip verification` |
| `local-commit-grant` | `rig-implement`, `rig-health` | `Approve always` | `Approve always (Recommended)`, `Ask per commit`, `Revoke` |
| `accepted-risk` | `rig-implement` | `Accept risk` | `Accept risk (Recommended)`, `Hold` |
| `delegation-model` | `rig-implement`, `rig-plan` | `Let the plugin route` | `Let the plugin route (Recommended)`, then roster entries with their task fit |
| `roster-proposal` | `rig-plan`, `rig-implement` | `Print snippet` | `Print snippet (Recommended)`, `Keep current`, `Show details` |

## Rules

- The leader asks, never a delegated child: rig role cards carry no `question` permission and the host denies it to the `general` subagent. A leader that is itself running as a delegated child returns the pending decision to its parent.
- The literal answer is the selected label with a trailing ` (Recommended)` removed. Pass it verbatim to the owning tool — `rig_trust` with `confirm` for `pr-trust`, `rig_git_grant` with `confirm` and `scope_acknowledged: true` for `local-commit-grant` — or record it as the run disposition for `accepted-risk`.
- A typed answer that is not the literal is not an approval: re-ask once with the selector, then ask in prose. For an authority-required decision (trust, persistent grant, accepted risk, publication), stop and report the decision as missing instead of assuming one; that comparison is leader-side.
- `question` never authorizes a guarded shell operation. The runtime permission prompt and `ctx.permission.assert` remain authoritative, so a selector answer cannot make push, force, destructive, history-rewriting, or an ungranted commit quiet.
- One-time commit consent is not a selector: **Approve** and **Deny** stay the runtime shell permission prompt on that exact commit. The `local-commit-grant` row covers only the persistent grant, recorded only after the literal `Approve always`.
- Publication is human-owned: `rig-release` never publishes or tags and has no selector decision.
- The `delegation-model` row is the leader's per-task choice from the configured roster. Its task-fit guidance stays advisory and free-first: mechanical, verifiable, and bulk work leans to a free model when the roster has one, risky work to the default paid model, complex work to the stronger fallback, and a cheap paid model is available for explicit picks. The roster values live in the plugin configuration, never here.
- The `roster-proposal` row never mutates configuration: `Print snippet` returns the exact replacement array, and the user edits `opencode.jsonc`.
- `code-remediate` records the `accepted-risk` disposition but keeps its current prose rule until a later revision links this reference.

## Availability

> Verified against OpenCode 2.4.3. Probe the installed host at runtime: a different input shape, a client without the UI, or a cancelled call takes the fallback below.

- When `question` is unavailable or cancelled, state the assumption and continue only for a reversible workflow choice.
- Trust, persistent grant, accepted risk, and publication decisions stop and are reported as missing. Never assume those.
