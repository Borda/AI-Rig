When the caller selects Codex pre-pass, check bridge availability and the diff:

```bash
# canonical check — target selector must be installed and enabled. Installed: own plugin's check_bridge.py.
# Dev tree (CLAUDE_PLUGIN_ROOT unset): every consumer ships a byte-identical manifested copy, so the first one
# found is the right one — no sibling plugin named, no variable borrowed from another fence
_CB="${CLAUDE_PLUGIN_ROOT:+$CLAUDE_PLUGIN_ROOT/bin/check_bridge.py}"
[ -n "$_CB" ] || _CB=$(ls plugins/cc_*/bin/check_bridge.py 2>/dev/null | head -1)
# -f guard: an empty path would make python run a __main__.py in the cwd instead of failing
[ -f "$_CB" ] && CODEX_STATUS=$(python -I "$_CB" --status 2>/dev/null) || CODEX_STATUS="absent"
CODEX_AVAILABLE=false
if [ "$CODEX_STATUS" = "available" ]; then
    CODEX_AVAILABLE=true
else
    echo "bridge@borda-ai-rig is $CODEX_STATUS — skipping pre-pass"
fi
[ "$CODEX_AVAILABLE" != true ] || python -I "${_CB%/*}/review_inventory.py" || echo "Review size unknown — check scope before choosing a partition"
```

**Skip** if:

- `bridge@borda-ai-rig` absent, stale or disabled (`CODEX_AVAILABLE` resolved `false` above)
- changes are formatting/comments/whitespace only and the pre-pass is optional — never skip on line count: a 1-line logic change on the main path is as risky as a large one. When selected as the required independent implementation challenge, the formatting-only skip does not apply.

**Run** when selected as the required challenge, or when an optional pre-pass covers new logic, functions, conditionals, error paths, or restructured code (requires `bridge@borda-ai-rig`):

```text
Skill(skill="bridge:review", args="Read-only adversarial review of the current working-tree changes, including in-scope non-ignored new files. Identify bugs, missed edge cases, and inconsistencies; do not apply fixes.")
```

**Size and scope.** Read the inventory as data. Use the same admitted paths for sizing and review. For a narrower caller scope, retain its exclusions. A failed inventory or nonempty `unknown` makes the line total uncertain. Inspect those paths before deciding size and report any uncovered paths. Never infer a small change from the subtotal alone.

- `tracked` uses the `against` partition below. `untracked` lists non-ignored new files in the same workspace outside `.temp`. For a partitioned review write a separate `{"task": "<same brief>", "paths": [<exact admitted new file names>]}` under the run directory and use the same wave procedure. Omit empty partitions. Treat links, binary files and unsupported names the peer cannot safely review as uncovered.
- Mixed work shares the three-wave total across both partitions, including restarts. Keep each partition’s digest and group numbers separate. Recheck the inventory before handoff and name any additions, changed scope or unfinished groups as unreviewed. A skipped or incomplete partition keeps the overall pre-pass incomplete and unscored. Apply no fixes until both partitions finish.

**Oversized diff** (optional; needs a bridge whose review accepts `--partition-file`): a diff too large for one 230 s call (inventory exceeds ~40 `files` or ~600 `known_lines`) is partitioned instead of sent whole. Write `{"task": "<the brief above>", "against": "HEAD"}` (the working-tree diff; a committed target uses `"range": "<A>..<B>"`) to a file inside the workspace (under the run dir), call `Skill(skill="bridge:review", args="--partition-file <path> --wave 1 --effort medium --timeout-seconds 230")`, then each later wave up to the envelope's `waves`, one at a time, adding `--expect-digest <wave 1 partition_digest>`. Run at most 3 waves in all, a restart's included, and report the groups left as unreviewed scope; apply no fix until the last wave returned, because a changed diff refuses every later wave, and a digest refusal restarts at wave 1 once before the rest is reported unreviewed. Keep each group's findings with its group number. A one-wave partition uses the split envelope's score and gap lines. Multi-wave partitions are scored after all waves run. No wave's envelope carries a `confidence` score (`incomplete` or `quota-exhausted`). After the last wave, use the lowest `splits[].confidence` across every wave's rows only when every group has one. Check that all expected group numbers are present and that no wave's `skipped` list names a file; a skipped file leaves the lane unscored and is named once as a gap, because a partition that skipped part of its scope covers less than the diff. To review only a narrower caller scope, list exactly those paths in a `paths` partition file instead of the whole diff. Otherwise leave the lane unscored and name each unscored or missing group once, with its observed status and `confidence_null_reason` if it ran. For a scored partition, build the lane's gaps from each group's original `splits[].confidence_gaps`, labeled `(-0.NN) split N: <limit>` by group number. Keep deductions only from the lowest-scoring group, using the smallest group number for ties. Use `(-0.00)` for every other group so the deductions reproduce the lane score. For either partition shape, carry a score only when the gap lines derive it to two decimals. Report an accounting mismatch as an unscored lane. When handing off the partition, retain the original group rows and the qualified gaps with the derived score. The pre-pass is complete only when every wave's groups completed; `skipped` paths and any failed group are unreviewed scope, never covered. A bridge that rejects the flag → send the single call above; any other `error` status is reported, never retried as the single call.

**Fallback**: status `absent`, `stale` or `disabled` → skip bridge dispatch. If an independent challenge is required, use another permitted independent route; if unavailable, report missing coverage and do not claim it passed.

Validate Codex findings and apply feasible authorized fixes. Seed cycle 1 with those findings only when the caller explicitly invokes an iterative loop; a clean or skipped pre-pass does not itself start one.
