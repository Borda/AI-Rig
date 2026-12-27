<!-- policy-sibling: plugins/CLAUDE.md §GitHub Reference Scoping (canonical), plugins/cc_foundry/rules/git-commit.md, plugins/cc_foundry/rules/_full/git-commit.md, plugins/cc_oss/skills/_shared/shepherd-voice.md — same GH #/@ scoping policy restated for this consumer's context. -->

Write for reader, not commit author.

| Element | Rule |
| -- | -- |
| Summary (DRAFT.md) | Elevator pitch in shepherd voice: hook line → 1–5 short win bullets (one per real win, never padded) → one-line upgrade call carrying any breaking/removed items (deprecations only as an optional heads-up clause). Contractions, "you", no hedging. No paragraph over 2 sentences; a long line gets split in two or distilled to its core. No PR refs, no count dumps ("12 bugs, 2 refinements") — name the wins instead. Bold at most one feature/API name per bullet |
| Feature heading | Bold title, period, then plain-English description — no jargon |
| PR numbers (CHANGELOG) | Full Markdown link — `([#947](https://github.com/owner/repo/pull/947))` |
| PR numbers (DRAFT.md) | Short inline ref — `(#947)` (every section except Summary, which carries none) — never `[#947](url)`; strip full links when sourcing from intermediate files |
| PR ref + fenced code block | Place `(#N)` at end of description text **before** opening fence — never after closing fence; trailing refs after fenced blocks invisible in rendered output |
| Issue refs | Never include `closes #N` / `fixes #N` in CHANGELOG or DRAFT.md |
| Bare `@name` scope | `@handle` only for a real GitHub user/org mention (Contributors line). Decorator or annotation name → backticks (`` `@cached` ``); role handle or other non-GitHub word → drop the `@` |
| Bare `#N` scope | `#N` only for a real PR/issue number. Ordinal or step ref → plain number or word (`1st`, `step 7`); code-shaped token (C macro, hex color) → backticks |
| Version numbers | In prose, write every version with a `v` prefix (`v0.25.0`, never bare `0.25.0`) so it reads apart from plain numbers; tags, code, filenames and manifest fields keep their own spelling |
| Code examples | Real usage that demos a new capability or illustrates a change (before/after); not pseudocode, never filler. An unchanged API with unchanged behaviour gets none |
| Tables | Use for option/preset comparisons; skip for single-item features. Exception: a significant measured performance gain on an unchanged API gets a before/after table (metric or workload, before, after, change) with its conditions, figures taken from a real measurement only |
| Breaking changes | Rare — use sparingly; false alarms scare users more than change itself |
| Notable changes entry (DRAFT.md) | Full version, never shortened, merged away or cut for length: a user who reads only this entry understands (1) the problem or need, with the condition it showed under, (2) how it is resolved, as behaviour they can observe, (3) every impact: who is affected, changed results, errors, speed, defaults, compatibility, limits, and what to do, or that nothing is needed. Plain sentences, as many as that takes; several effects → sub-bullets. No internal names, refactoring or code-path detail unless a user has to act on it. State only what the diff, PR or issue shows; an unknown cause or effect is left out, never guessed. An unpatched vulnerability keeps its withheld text. The CHANGELOG entry may stay one line |
| Fix items | Say what was broken and under what condition — not just "fixed X" |
| Changed items | Behaviour changes only — old behaviour → new behaviour |
| Deprecated items | Name old API and replacement; omit removal version if unknown |
| Removed items | State deprecated-since version and migration target; scheduled removal of an already-deprecated API → listed under the guide's Scheduled changes, calm and reassuring (planned, announced earlier, replacement ready, a final reminder), never alarm |

> **Breaking vs Deprecated**: Normal flow is deprecate → announce removal version → Removed. Breaking Changes = rare case where **public API or user-facing behaviour** breaks **immediately** on upgrade, no prior warning, no fallback — including dependency version incompatibilities affecting users directly. A raised runtime dependency minimum is always Breaking Changes: it cannot be deprecated first. Private API and test changes never Breaking Changes. Old behaviour still works (even with deprecation warning) → belongs in Deprecated, not here. When in doubt, not Breaking Changes

Bad/good examples:

- Bad: `"refactor: extract UserService from monolith"` → Good: `"User management is now ~40% faster"`
- Bad: `"Fix auth bug"` → Good: `"Fixed login failure for email addresses containing special characters"`
- Notable changes, bad: `"Fixed CSV export encoding. (#12)"` → Good: `"**CSV export** — Names with accents were saved as unreadable characters when the export ran on Windows, so other programs could not match those rows. Exports are now written as UTF-8 on every system. Files exported earlier on Windows stay damaged: export them again. Nothing changes on Linux and macOS. (#12)"`

**Contributors rules:**

- List **every** PR author in range — human and bot alike; community acknowledgement essential for growth
- **Bots**: collect all bot handles (accounts ending in `[bot]` or known bots like `dependabot`, `renovate`, `github-actions`), render as single italic line at bottom of section: `*Automated contributions: @bot1, @bot2*` — never list bots individually
- **NEVER guess or hallucinate real name.** Wrong name in public release notes = serious error. When in doubt, omit name entirely.
- **Name lookup protocol** — run for every human contributor @handle before writing entry:
  1. `gh api /users/<handle> --jq '.name'` — if non-null and non-empty, use as real name (high confidence)
  2. LinkedIn already resolved by **Extract contributors** phase (SKILL.md — ordered grounding chain: GitHub Social Accounts API → `.blog` field → personal-page scan → past-releases reuse; never by name at any step) — reuse value carried in `$CONTRIBUTORS_FILE` verbatim, don't re-look-up or re-derive here
  3. If name still uncertain: use `@handle` only — no name field
- Format when name confirmed: `* **Full Name** (@handle) ([LinkedIn](url)) – *noun phrase*`
- Format when name not confirmed: `* @handle – *noun phrase*`
- LinkedIn optional — include only when already resolved by Extract contributors; never construct URL by guessing, never re-look-up here
- New contributors get welcome sentence above list
- Maintainer always listed last with infra / CI / docs scope
- Precede Contributors section with `---` separator

<!-- policy-sibling: plugins/cc_foundry/rules/public-github.md, plugins/cc_foundry/rules/_full/public-github.md, plugins/cc_oss/skills/release/modes/demo.md, plugins/cc_oss/skills/release/modes/notes-draft.md, plugins/cc_oss/skills/release/modes/release-draft-template.md, plugins/cc_oss/skills/release/templates/release-draft.md — AI_RIG_FOOTER opt-out wording restated for each consumer; edit all seven together. -->

**Last line (required):**

Every release entry must end with:

`**Full changelog**: https://github.com/[org]/[repo]/compare/vPREV...vNEXT`

- Must be final line of entry, after Contributors section — no notes, annotations, separators, or prose may follow; the one exception is `DRAFT.md`'s closing drafted-by line from `templates/release-draft.md` (omitted when `printenv AI_RIG_FOOTER`, run bare (no redirect, no `|| true`), prints `off`, any case), which is never part of a `CHANGELOG.md` entry
- Never omit, even for patch releases
