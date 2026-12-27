# Documentation writing

Load on demand: read this before writing or restructuring a human-facing page in this repository. `CLAUDE.md` and `AGENTS.md` point here.

Applies to human-facing pages: READMEs, `docs/`, `DEVELOPMENT.md`, `CONTRIBUTING.md`. Instruction files follow the compression tiers in `plugins/CLAUDE.md` instead. Generic Markdown rules (no hard wrap, structure selection) ship with Foundry and Codex Rig; only repository specifics follow.

## Shape

- Look again at a paragraph or list item of about 60 words, a table cell of about 45, or three prose paragraphs in a row. These are prompts to review, not limits: one indivisible thought stays whole.
- Use the smallest structure that fits: bullets and sub-bullets, numbered steps, table, blockquote or alert, `<details>`, a new subheading. Causal argument stays prose, in short paragraphs.
- Never split into a one-item list or a one-row table.
- A table cell holds the short answer; long detail goes to a list below the table or into `<details>`. A numeric column header carries its unit.
- Add an animated SVG when a flow, its gates or its fan-out is hard to follow in text; style and upkeep follow `plugins/BRANDING.md` and `plugins/CLAUDE.md` §Skill Diagram Sync. Render it once before embedding.

## Keep the facts

- Restructuring changes no fact: keep code blocks, commands, paths, links, numbers, units, dates and every not, never, only, unless, must and may. Compare the result with `HEAD` for losses.
- A sub-bullet inherits its parent's subject and condition. Nest only what holds inside them; a rule that also applies elsewhere, or covers the opposite branch, stays a sibling.
- Keep existing heading text, because other pages link to the anchors; add subheadings instead.
- Before editing, search tests and scripts for the file name: contract tests pin some sentences and table rows.
- A stale or contradictory fact found while restructuring is reported, or fixed as a separate, source-checked change.

## Two renderers

- Every page is read on GitHub and on the MkDocs site. Write GitHub-style Markdown; `docs/hooks.py` re-indents sublists and enables Markdown inside a `<details>` that starts its own line.
- An alert marker (`> [!NOTE]`) stands alone on its line, followed by a bare `>` line.
- The site merges a bullet list into a numbered list that sits directly above it: put a lead-in line between them.
- The site can flatten what follows a blank-line paragraph inside a list item: prefer labelled sublists with no blank lines.
- After a structural change, build the site with `mkdocs build --strict` and compare its warnings with those from `HEAD`.

## Voice

- Peer to peer, direct, specific; keep the author's first person. No marketing, filler or summaries that add nothing.
- Present AI-Rig and its plugins as a professional rig shaped by open-source work, never as personal tooling. First person is for advice ("I'd start small"), not for introducing a product ("I built …").
- A broad documentation revision ends with a developer-advocate read in the shepherd voice (`plugins/cc_oss/skills/_shared/shepherd-voice.md`).
