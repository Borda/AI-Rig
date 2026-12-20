# Codemap-py — skills

[← Codemap-py README](../README.md)

The six skills, their purposes and how both runtimes expose them. Each skill does one job, and the table below also says what each one leaves to you.

<a id="-six-skills"></a>

## 🔧 Six skills

| At a glance | Detail |
| -- | -- |
| Claude | `/codemap-py:<skill>` |
| Codex | `$codemap-py:<skill>` |
| Contract | [`shared/capability-contract.md`](../shared/capability-contract.md) |

Both runtimes expose these names:

The skill table lives in the [README](../README.md#skills); both runtimes expose the same six names.

Claude uses `/codemap-py:<skill>`. Codex uses `$codemap-py:<skill>`.

The shared contract is [`shared/capability-contract.md`](../shared/capability-contract.md); it is the authority for exit codes, completeness metadata, and static-analysis caveats.

What each skill does not do:

| Skill | It does not do |
| -- | -- |
| `scan-codebase` | Answer a query or validate runtime behavior. |
| `query-code` | Rename symbols, rebuild explicitly requested indexes, or replace source/test verification. |
| `test-impact` | Prove tests pass or resolve dynamic dispatch invisible to the static graph. |
| `rename-refs` | Guarantee dynamic, cross-repository, or inheritance references are covered. |
| `integration` | Mutate remote services, global instructions, or an installed cache directly. |
| `debrief-coding` | Build/query the index or validate installation health. |

Codex questions:

- Codex asks only for a genuinely missing decision, material input or protected action.
  - Authorized preparation, internal recovery and completion need no new consent.
  - Recovery guidance is self-contained in this package; it does not require Codex Rig to be installed.
- Questions prefer permitted synchronous input, then this plugin's packaged native terminal form (`ask_user`).
  - The form waits for the answer, binds it to the decision ID and frozen scope digest, and does not emit a second assistant question message.
  - Closed choices use a selectable list; open-ended indexes, ranges, severity combinations and exact-token confirmations use native text input with the complete grammar.
- The form performs no commands, repository writes, credential reads, network access or permission changes.
  - No answer, cancellation or unsupported input grants consent.
  - Explicit Approve/Deny replies bind to one unchanged, unambiguous conversational decision; ambiguity, supersession, exact-token/digest and runtime-permission rules remain enforced.
- When plain text is required, all context, reports, confidence and limitations come before the question.
  - The question and complete options or accepted input syntax are the final terminal block, with no trailing summary or status.
  - The fallback is delivered once, in the final response.
- A dismissed question stays pending; the root checks another suitable control, then asks once in plain chat if none remains usable.
- Headless hosts retain an explicit unresolved-input fallback. Claude-specific question behavior is unchanged.
- Each plugin ships its own provider; no sibling installation or user-settings change is required.
  - Host restrictions still apply, and this does not override a plain-text-only host.
  - Details: [short shared guide](../shared/codex-user-questions.md).

See also:

- [Codemap-py — adaptive use](adaptive-use.md)
- [Codemap-py — build and query the index](scan-and-query.md)
- [Codemap-py — honest limits](limits.md)
- [Codemap-py — benchmark evidence](benchmarks.md)
- [Codemap-py — integration with other plugins](integration.md)
- [Codemap-py — test impact, rename and telemetry](test-impact-and-rename.md)
- [Codemap-py — architecture and index locations](architecture.md)
- [Codemap-py — troubleshooting](troubleshooting.md)
- [Codemap-py — configuration and compatibility](configuration.md)
