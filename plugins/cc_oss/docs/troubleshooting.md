# OSS — troubleshooting

[📖 OSS README](../README.md)

Symptoms, causes and fixes for common oss problems. Most of these are common and quick to fix; find your symptom below.

| At a glance |  |
| -- | -- |
| Use when | A command fails or a state looks wrong |
| Related | [/oss:review](review.md) · [/oss:resolve](resolve.md) · [setup and configuration](configuration.md) |

______________________________________________________________________

<a id="troubleshooting"></a>

## 🔍 Troubleshooting

**`/oss:review` skips Tier 2 agents**

Review dimensions are scope-selected and the default fan-out is capped. Install `foundry` for specialized agents; otherwise the selected work uses `general-purpose` fallbacks. Install `bridge@borda-ai-rig` only if you want optional Codex co-review.

**A question is blocked with "oss:review report gate"**

The gate holds only the owning workflow's follow-up until its report and matching current-turn header table are verified. Diagnostic/recovery questions remain available. Finish the producer, print the required current output, then retry the follow-up.

**`/oss:review` uses general-purpose agents instead of specialist agents**

`foundry` plugin not installed or not detected. Install: `claude plugin install foundry@borda-ai-rig`. All skills degrade gracefully to general-purpose agents when `foundry` is absent.

**`/oss:resolve` pauses mid-run asking for confirmation**

It should not on the normal path: every decision (items, commit mode, grouping, dispatch width, push intent, post-PR action) is asked at the item-selection gate, and the push itself is confirmed at the end unless you chose "don't push". A later question means one of:

- you chose `Custom` dispatch (group preview);
- an item's status could not be confirmed;
- you left the push question unanswered at the gate;
- the recorded push answer or typed labels were lost (for example after resuming in a fresh session).

A `git push` permission prompt or push-guard message comes from your harness or another plugin, not from resolve.

**`/oss:resolve` aborts with "too many conflicted files"**

More than 20 files have semantic conflicts. Resolve aborts rather than guessing intent at scale. Review the conflict list in the output, resolve the most complex manually, then re-run resolve on the remainder.

**`/oss:release` reports a version or release-state problem**

The readiness audit found a version-consistency or release-state gap. Review the audit table, update the project manifest/changelog as appropriate, and re-run `/oss:release audit [version]`; this skill does not edit package versions for you.

**`/oss:analyse` returns stale data**

Cached GitHub API responses are served from `.cache/gh/`. Delete the cache file for the thread number, or clear `.cache/gh/`, for a fresh fetch.

**Skills not found after install**

Run `claude plugin install oss@borda-ai-rig` again, then `/reload-plugins` in Claude Code.

See also: [OSS — /oss:analyse](analyse.md) · [OSS — /oss:review](review.md) · [OSS — /oss:resolve](resolve.md) · [OSS — /oss:release](release.md) · [OSS — agents reference](agents.md) · [OSS — setup and configuration](configuration.md)
