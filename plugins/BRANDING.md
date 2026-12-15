# Visual Branding

One look for every visual asset in this repository, so a reader moving between plugins reads the same shapes and colors the same way. This document owns style. When to draw or update a diagram, and what it may claim, stays with `CLAUDE.md` §Skill Diagram Sync and `AGENTS.md` §Diagram Sync.

## Asset families

| Family | Where | Style source |
| -- | -- | -- |
| Diagrams | `<plugin>/assets/images/*-arch*.svg` | this document |
| Plugin marks | `<plugin>/assets/<plugin>.svg` | §Plugin marks |
| Documentation site | `docs/stylesheets/theme.css` | the CSS file itself |
| Screenshots | `*.png` under `assets/images/` or `docs/assets/` | real output, never restyled by hand; one exception: a faithful 1:1 SVG redraw when the text must stay greppable, with the original layout, colours and strings kept (`docs/assets/images/brainstorm-map-tree.svg`) |

To start a new diagram, copy the `<style>` and `<defs>` blocks of an existing one, such as `opencode-rig/assets/images/challenge-arch.svg`. Do not invent a second palette, font or card shape.

## Canvas

| Item | Value |
| -- | -- |
| Width | `viewBox="0 0 960 <height>"`, with matching `width` and `height` |
| Background | `#f8f9ff`, then a dot grid: 26 px pattern of `#dde0f4` dots |
| Margins | 40 px left and right |
| Accessibility | `role="img"`, `aria-labelledby="t d"`, a `<title>` and a `<desc>` |
| Header | title 28 px bold `#1c2150` at y 56; subtitle 13.5 px `#6b72a8` at y 82 |
| Legend | one row near y 115, 10.5 px `#454d87`, only the shapes the diagram uses |
| Footer | 11 px `#6b72a8`: non-normative status, normative source, update rule |

## Color by meaning

A color states a role. It is never decoration.

| Role | Line or stripe | Text | Tint |
| -- | -- | -- | -- |
| Ink (titles, borders) | `#1c2150` | `#1c2150` | `#ffffff` |
| Main flow | `#5b66b3`, stripe `#6670b8` | `#4b559f` | `#e3e6f7` |
| Agent spawn, loop | `#7a5ae0` | `#6a46d1` | `#ece6fd` |
| User gate, check | `#e0a010` | `#a86f00` | `#fff0c9` |
| Success, exit | `#2f9e73` | `#1f7a58` | `#dcf5e9` |
| Skip, branch, failure path | `#d6284a` | `#b83a2b` | `#fee6e2` |
| Stop (end of the run) | `#e0503f` | `#b83a2b` | `#fee6e2` |

Body text is `#363d75`; card faces are `#c8ccf2` (side) and `#dde0f4` (bottom). The one-line promise under the legend is bold `#145e55`.

## Type

- Text: `Inter, "SF Pro Text", -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif`.
- Kickers and code labels: `ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`, 10.5 px bold.
- Sizes: 14.5 px card title (14 px in the OpenCode Rig and Colab session diagrams), 12 px card body with 16 px line step, 10.5 px minimum.
- Bold `<tspan>` in ink marks the key noun; italic marks a condition or bound.

## Shapes

- **Card**: white rectangle, 1.45 px ink border, 4 px raised side and bottom faces, 5.5 px accent stripe on the left. Kicker, title, then at most four fragment lines.
- **Conditional card**: the same with a `6 4` dashed border: runs only on its condition, or ends the run.
- **Agent spawn**: the violet slab (`#slab`). **User gate**: the amber hexagon with a check (`#gate`).
- **Section label**: 4.5 px accent bar, 11 px bold letter-spaced capitals, a `#c8ccf2` rule to the right margin.
- **Arrow**: 2 px, arrow head in the line color; loops are dashed `5 4`.
- **Pill**: 19.5 px high, tint fill, 1.1 px role-color border, 10.5 px bold label naming the condition.

## Motion

Cards draw in top to bottom and arrows follow, each with a later `--d` or `--w` delay; one small packet may travel the main path. Every diagram keeps the `prefers-reduced-motion` rule, and must read correctly as a still image. No script, external font or link: it has to render inside an `<img>` on GitHub.

## Plugin marks

A plugin mark is optional and only needed where a host shows an icon (Codex `composerIcon`, `logo`, `brandColor`). Follow `bridge_cc-codex/assets/bridge.svg`: 128 px square, corner radius 24, `#1F2937` ground, `#F9FAFB` main stroke, `#60A5FA` accent, round caps, with `<title>` and `<desc>`. Set `brandColor` to the ground color.

## Before committing

1. Render it once and look: nothing overlaps or leaves the canvas. `inkscape <file>.svg -o <out>.png` works for a still.
2. Keep every fact in `<text>`, so it stays searchable and testable.
3. Check the claims against the normative source, not against the previous picture.

## Known drift

This document records what the diagrams do today; where they differ, the value above is the one to use. Some older diagrams use `#2c3366` or `#454d87` for body text. Align them when a diagram is edited for another reason. The documentation site and plugin marks keep their own palettes on purpose: the site documents both hosts and uses neither brand color.
