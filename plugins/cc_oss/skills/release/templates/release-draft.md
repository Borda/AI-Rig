# [Release version] — [Release name]

## 📋 Summary

> Summary guidance:
>
> - Write an elevator pitch from one developer to another, readable in ten seconds. Render it from the executive summary and highlights; never paste their paragraphs. Keep paragraphs to at most two sentences; split or distill long lines.
> - Use one plain-language hook line of at most 25 words, one to five real win bullets of at most 20 words each, and one upgrade-call line.
> - Order wins by impact; never pad—a one-fix patch gets one bullet. Bold at most one feature/API name per win.
> - Describe user outcomes without copying Spotlight or Notable sentences. Keep PR references in Spotlights and Notable changes.
> - Put breaking or removed items in the upgrade call, not the win bullets; a deprecation may add an optional heads-up clause there. State who should upgrade and what it costs, such as “Drop-in upgrade, no code changes” or “One rename to handle—see Migration guide.” While a regression or breaking defect of this release is open or waived, the call names it and never promises a drop-in upgrade.
> - `--append` cycles re-fold this section and may add one `**New since last draft:**` pointer line after the upgrade call; it names new wins only and is outside the win count.

[Release hook]

- [User-facing win]

[Upgrade guidance]

## ✨ Spotlights / highlights

> Present the top three to five features or fixes. Each gets the form that fits: a short code example that demos a new capability or illustrates a change (before/after for a changed behaviour), or, when the API holds and a measured performance gain is significant, a compact before/after table with its conditions instead of code. Never invent figures.

[Release highlights]

## 🔄 Migration guide

> Split the guide under `### ⚠️ Breaking changes` (worked before, now fails or behaves differently, without prior warning or a deprecation shim), `### 📅 Scheduled changes` (removals or changes of something an earlier release deprecated with a warning: a clarification and final reminder, calm wording) and `### 🗑️ New deprecations`, omitting empty ones. Classify an API removed after a prior release deprecated it with a warning and forwarding as ❌ Removed and list it under Scheduled changes, not Breaking changes. Every Breaking, Scheduled or Deprecated symbol carries one before/after snippet, its affected call sites listed under it, in the shape defined in `SKILL.md` “Draft migration guide” (Snippet shape). If none, say “No breaking changes, deprecations or removals in this release.”

[Migration guidance]

> Use the draft migration guide content; do not regenerate it independently.

## 📝 Notable changes

> Group significant changes by area or component; list all supporting PRs and commits. This is the full account, never a shortened one: every user-visible change stands here, also one the Summary or a Spotlight names. Each entry is written so that a user who reads nothing else understands what the problem or need was, how it is resolved, and every effect on them (`guidelines/writing-rules.md` “Notable changes entry”).

[Notable changes]

> Each category is one collapsed `<details>` block, never a `###` heading: keep the bold `<summary>` label, the blank line after it and the one before `</details>`; an empty category drops its whole block.

<details>
<summary><b>🚀 Added</b></summary>

- **Feature Name** — what users could not do or had to work around before. What they can do now and how to use it. Who benefits, defaults, limits and requirements. (#PR or commit)

</details>

<details>
<summary><b>⚠️ Breaking Changes</b></summary>

- **[Area]** — what worked before and why it had to change. What happens now on upgrade, and to whom. What callers must do to migrate. (#PR or commit)

</details>

<details>
<summary><b>🌱 Changed</b></summary>

- **[Area]** — the old behaviour and what was wrong with it for users. The new behaviour. What users will notice, in results, speed, defaults or output, and whether they have to do anything. (#PR or commit)

</details>

<details>
<summary><b>🗑️ Deprecated</b></summary>

- `OLD_NAME` deprecated in favour of `NEW_NAME` — why the old one is going away, what users see until then, and what to change. (#PR or commit)

</details>

<details>
<summary><b>❌ Removed</b></summary>

- `OLD_API` removed (deprecated since vX.Y) — why it went, who is affected and what they see if they still use it. Migrate to `NEW_API`. (#PR or commit)

</details>

<details>
<summary><b>🔧 Fixed</b></summary>

- **[Area]** — what went wrong, under which condition, and what it did to users (error, wrong result, lost data, slowdown). How it behaves now. Whether earlier results or workarounds need attention. (#PR or commit)

</details>

## 🏆 Contributors

- **[Contributor name]** ([Optional verified handle or profile links]) — [Contribution summary].

> Contributors follow the canonical format in `SKILL.md` “Extract contributors”.

______________________________________________________________________

**Full changelog**: [Full changelog URL]

*Drafted by [`/oss:release`](https://borda.github.io/AI-Rig/cc_oss/#oss-release), an AI skill in **[AI Rig](https://github.com/Borda/AI-Rig)**. If it saved you time, a ⭐ helps others find it.*

> Keep the closing drafted-by line exactly as written, as the last line after the changelog link; when `printenv AI_RIG_FOOTER`, run bare (no redirect, no `|| true`), prints `off` (any case), delete that line instead (empty output with exit 1 means unset: keep it). Replace every square-bracket placeholder text (not Markdown link labels such as `[LinkedIn](url)` or `[#947](url)`) with verified release content; omit unused optional fields and empty categories. The changelog link has the shape `https://github.com/<owner>/<repo>/compare/<previous tag>...<new tag>`. Writing notes are template instructions, not release-note content. <!-- policy-sibling: plugins/cc_foundry/rules/public-github.md, plugins/cc_foundry/rules/_full/public-github.md, plugins/cc_oss/skills/release/guidelines/writing-rules.md, plugins/cc_oss/skills/release/modes/demo.md, plugins/cc_oss/skills/release/modes/notes-draft.md, plugins/cc_oss/skills/release/modes/release-draft-template.md — AI_RIG_FOOTER opt-out wording restated for each consumer; edit all seven together. -->
