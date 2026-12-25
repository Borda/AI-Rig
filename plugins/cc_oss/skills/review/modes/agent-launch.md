<!-- file: agent-launch.md — consumers: SKILL.md -->

<!-- fragment — execute inline at the matching workflow step -->

<!-- consumer: /oss:review -->

## Step 2: Codex + parallel agent launch

Set up run directory (shared by all agents) and resolve skill paths.

**Step 2 prelude — one call**: the run-dir allocation, then the file-handoff protocol, Codex availability and the agent prompt templates, all in one block; nothing between them depends on a decision.

<!-- loads: agent-prompts.md -->

<!-- loads: provision-env.md, claim-repro.md -->

```bash
# timeout: 20000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CR=$'\r'
TIMESTAMP=$(date -u +%Y-%m-%dT%H-%M-%SZ)
IFS= read -r _REPORT_BASE < "${TMPDIR:-/tmp}/oss-review-orig-root-${CSID}" 2>/dev/null || _REPORT_BASE=""
_RUN_BASE=.
if [ -s "${TMPDIR:-/tmp}/oss-review-wt-${CSID}" ] || grep -qx 'WT_ENABLED=true' "${TMPDIR:-/tmp}/oss-review-flags-${CSID}" 2>/dev/null; then
    [ -n "$_REPORT_BASE" ] || { echo "! BLOCKED — original review checkout path unavailable"; exit 1; }
    _RUN_BASE=$_REPORT_BASE
fi
_RUN_ROOT=$(cd -- "$_RUN_BASE" && pwd -P) || { echo "! BLOCKED — review checkout path unavailable: $_RUN_BASE"; exit 1; }
# Git Bash converts argv paths for native Python, but the sentinel carries literal text.
if command -v cygpath >/dev/null 2>&1; then
    _RUN_ROOT=$(cygpath -m "$_RUN_ROOT") || { echo "! BLOCKED — review checkout path conversion failed"; exit 1; }
fi
RUN_DIR="$_RUN_ROOT/.temp/review/$TIMESTAMP"
if [ "$_RUN_BASE" = . ]; then
    mkdir -p "$RUN_DIR" || { echo "! BLOCKED — run directory allocation failed: $RUN_DIR"; exit 1; }  # timeout: 5000
else
    # Multiple snapshots can share the invoking checkout and start in the same second.
    mkdir -p "${RUN_DIR%/*}" && _ALLOCATED_RUN=$(mktemp -d "$RUN_DIR-XXXXXX") ||
        { echo "! BLOCKED — run directory allocation failed: $RUN_DIR"; exit 1; }  # timeout: 5000
    RUN_DIR=$_ALLOCATED_RUN
fi
# Keep the handoff path usable across agent shells and after worktree exit.
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" -- "${RUN_DIR%$_CR}" || exit $?
[ -n "$_REPORT_BASE" ] || _REPORT_BASE="$(pwd)"
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || CLEAN_ARGS=""
# fail closed: a lost/emptied sentinel must never fall through into a bare "pr-" directory nothing can find later
[[ "$CLEAN_ARGS" =~ ^[0-9]+$ ]] || { echo "! BLOCKED — PR tag sentinel empty or non-numeric ('$CLEAN_ARGS') — refusing to allocate a report dir"; exit 1; }
# fill-gaps without a written plan must never fall through to a plain run at the current head
IFS= read -r _FILL_REPORT < "${TMPDIR:-/tmp}/oss-review-fill-report-${CSID}" 2>/dev/null || _FILL_REPORT=""
IFS= read -r _FILL_HEAD < "${TMPDIR:-/tmp}/oss-review-fill-head-${CSID}" 2>/dev/null || _FILL_HEAD=""
[ -z "$_FILL_REPORT" ] || [ -n "$_FILL_HEAD" ] || { echo "! BLOCKED — --fill-gaps has no plan (fill-gaps gate not passed); refusing to allocate a report dir"; exit 1; }
# Step 0 writes the canonical PR number. The allocator includes archived padded runs when choosing the next index.
PR_REPORT_DIR="$_REPORT_BASE/.reports/review/pr-$CLEAN_ARGS"
REPORT_DIR=$(python -I "$PLUGIN_ROOT/bin/next_run_dir.py" --pr-dir "$PR_REPORT_DIR") || { echo "! BLOCKED — report directory allocation failed"; exit 1; } # timeout: 5000
[ -n "$REPORT_DIR" ] && [ -d "$REPORT_DIR" ] || { echo "! BLOCKED — report allocator returned no directory"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-report-dir-${CSID}" -- "${REPORT_DIR%$_CR}" || exit $?;  # persist for contract-write
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
_HEAD_SHA=$(jq -br '.headRefOid // empty' "$SNAP_DIR/pr-meta.json" 2>/dev/null)
_FROZEN_HEAD="$_HEAD_SHA"  # full snapshot head: the run record freezes it; head-sha.txt keeps the fill-gaps plan string
_RUN_MODE=fresh
# fill-gaps: keep the prior run's exact revision string — carried candidates bind to it (modes/fill-gaps.md)
if [ -n "$_FILL_HEAD" ]; then
    _RUN_MODE=fill-gaps
    _HEAD_SHA="$_FILL_HEAD"
    cp "${TMPDIR:-/tmp}/oss-review-fill-plan-${CSID}" "$RUN_DIR/fill-gaps.json" &&
        cp "$RUN_DIR/fill-gaps.json" "$REPORT_DIR/fill-gaps.json" || exit 1
fi
_HEAD_RE='^([0-9a-f]{7,40}|[0-9a-f]{64})$'
[[ "$_HEAD_SHA" =~ $_HEAD_RE ]] || { echo "! BLOCKED — frozen review head unavailable"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$RUN_DIR/head-sha.txt" -- "$_HEAD_SHA" &&
    cp "$RUN_DIR/head-sha.txt" "$REPORT_DIR/head-sha.txt" &&
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$RUN_DIR/review-mode.txt" -- "$_RUN_MODE" &&
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$RUN_DIR/report-dir.txt" -- "$REPORT_DIR" &&
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$RUN_DIR/snapshot-dir.txt" -- "$SNAP_DIR" || exit $?
# _OSS_SHARED + REVIEW_SKILL_DIR were persisted by Step 0 (Check 41)
IFS= read -r _OSS_SHARED < "${TMPDIR:-/tmp}/review-oss-shared-${CSID}" 2>/dev/null || _OSS_SHARED=""
IFS= read -r REVIEW_SKILL_DIR < "${TMPDIR:-/tmp}/review-skill-dir-${CSID}" 2>/dev/null || REVIEW_SKILL_DIR=""
# run record (bin/run_record.py): one JSON state document in $RUN_DIR; the sentinels and files above stay as compatibility writes
IFS= read -r _WORKTREE < "${TMPDIR:-/tmp}/oss-review-wt-${CSID}" 2>/dev/null || _WORKTREE=""
IFS= read -r _PRIOR_RES < "${TMPDIR:-/tmp}/oss-review-prior-resolution-${CSID}" 2>/dev/null || _PRIOR_RES=""
IFS= read -r REPLY_MODE < "${TMPDIR:-/tmp}/oss-review-reply-${CSID}" 2>/dev/null || REPLY_MODE=false
# Step 1 mode flags (modes/scope-detection.md): state file read as data, never sourced; missing sentinel = every flag false, later lines win
_MODE_FLAGS_FILE="${TMPDIR:-/tmp}/oss-review-mode-flags-${CLEAN_ARGS}-${CSID}"
PR_TYPE=""; DOCS_TYPING_MODE=false; TESTS_CI_MODE=false; CICD_ONLY_MODE=false; DOCS_ONLY_MODE=false; DOCS_CICD_MODE=false
[ -f "$_MODE_FLAGS_FILE" ] && while IFS='=' read -r _SK _SV; do case "$_SK" in PR_TYPE) PR_TYPE=$_SV ;; DOCS_TYPING_MODE) DOCS_TYPING_MODE=$_SV ;; TESTS_CI_MODE) TESTS_CI_MODE=$_SV ;; CICD_ONLY_MODE) CICD_ONLY_MODE=$_SV ;; DOCS_ONLY_MODE) DOCS_ONLY_MODE=$_SV ;; DOCS_CICD_MODE) DOCS_CICD_MODE=$_SV ;; esac; done < "$_MODE_FLAGS_FILE"
python -I "$PLUGIN_ROOT/bin/run_record.py" init --run-dir "$RUN_DIR" --skill review --head "$_FROZEN_HEAD" || { echo "! BLOCKED — run record init refused (reason above)"; exit 1; }  # timeout: 5000
jq -bn --arg pr "$CLEAN_ARGS" --arg mode "$_RUN_MODE" --arg identity "$_HEAD_SHA" --arg report_dir "$REPORT_DIR" --arg snapshot_dir "$SNAP_DIR" --arg orig_root "$_REPORT_BASE" --arg worktree "$_WORKTREE" --arg oss_shared "$_OSS_SHARED" --arg skill_dir "$REVIEW_SKILL_DIR" --arg fill_report "$_FILL_REPORT" --arg prior_resolution "$_PRIOR_RES" --arg cicd_only_mode "$CICD_ONLY_MODE" --arg docs_only_mode "$DOCS_ONLY_MODE" --arg docs_cicd_mode "$DOCS_CICD_MODE" --arg pr_type "$PR_TYPE" --arg docs_typing_mode "$DOCS_TYPING_MODE" --arg tests_ci_mode "$TESTS_CI_MODE" --arg reply_mode "$REPLY_MODE" '{pr: $pr, run_mode: $mode, reviewed_identity: $identity, report_dir: $report_dir, snapshot_dir: $snapshot_dir, pr_meta_file: ($snapshot_dir + "/pr-meta.json"), changed_files_file: ($snapshot_dir + "/files.txt"), orig_root: $orig_root, worktree: $worktree, oss_shared: $oss_shared, skill_dir: $skill_dir, fill_report: $fill_report, prior_resolution: $prior_resolution, cicd_only_mode: $cicd_only_mode, docs_only_mode: $docs_only_mode, docs_cicd_mode: $docs_cicd_mode, pr_type: $pr_type, docs_typing_mode: $docs_typing_mode, tests_ci_mode: $tests_ci_mode, reply_mode: $reply_mode}' |
    python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$RUN_DIR" --section scope --value-stdin || { echo "! BLOCKED — run record scope write refused (reason above)"; exit 1; }  # timeout: 5000
cat "$_OSS_SHARED/file-handoff-protocol.md" 2>/dev/null || echo "⚠ file-handoff-protocol.md absent — continuing without it"
CODEX_STATUS=$(python -I "$PLUGIN_ROOT/bin/check_bridge.py" --status 2>/dev/null || echo "absent")
_CR=$'\r'; CODEX_STATUS=${CODEX_STATUS%$_CR}  # native Windows Python ends the line with CR, which command substitution keeps
if [ "$CODEX_STATUS" = "available" ]; then CODEX_AVAILABLE=1; echo "bridge@borda-ai-rig available"; else CODEX_AVAILABLE=0; echo "⚠ bridge@borda-ai-rig is ${CODEX_STATUS} — skipping co-review"; fi
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-codex-available-${CSID}" -- "$CODEX_AVAILABLE" || exit $?
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$REVIEW_SKILL_DIR/templates/agent-prompts.md"  # timeout: 10000
```

Follow the handoff protocol above. File absent → warn and continue without it.

**Run record** — the prelude's `run_record.py init` creates `$RUN_DIR/run-record.json`: `frozen_head` = full snapshot head (a fill-gaps run keeps the plan's exact identity in `scope.reviewed_identity`, `head-sha.txt` unchanged). `scope` mirrors the sentinels Steps 0–1 wrote: `pr`, `run_mode`, `report_dir`, `snapshot_dir`, `pr_meta_file` (PR body), `changed_files_file`, `orig_root`, `worktree`, `oss_shared`, `skill_dir`, `fill_report`, `prior_resolution`, the Step 1 mode flags `cicd_only_mode`, `docs_only_mode`, `docs_cicd_mode`, `docs_typing_mode`, `tests_ci_mode` (strings `true`/`false`, missing sentinel = `false`) with `pr_type` (missing = empty), all read as data from `oss-review-mode-flags`, and `reply_mode` from `oss-review-reply`. `oss-review-run-dir`, `oss-review-report-dir`, `head-sha.txt` and the other run-dir files stay written as compatibility copies: hooks, prompt templates and `find_review_report.py` read them. No record exists before this block: a compaction in Steps 0–1 restarts at Step 0. Later steps read the record, never report text, branch names, fences or conversation (resume rule at the wake-up block below).

**CI replay — right after the prelude.** Step 0's CI observation ran before `init`, so its gate lives only in sentinels. Run the loaded `modes/ci-status.md` §Run record block once now: it writes the `ci-gate` (`observation` `initial`) and `ci-initial-grant` decisions from them. No gate sentinel (direct report, no PR observation) → it prints a skip line and the run continues. Idempotent.

**Reviewer environment and author claims — before the PR-code gate plans its command.** Load and follow `modes/provision-env.md` (provision block) and `modes/claim-repro.md` §1, in that order. Write the count and closed claim records from the frozen source before running the extract block. Run the §1 record block right after extraction, including early exits, to write the `claims-extracted` decision. Provisioning supplies `env_python` from `$RUN_DIR/review-env.json` for the gate's exact argv binding. Docs-only mode skips both steps.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r REVIEW_SKILL_DIR < "${TMPDIR:-/tmp}/review-skill-dir-${CSID}" 2>/dev/null || REVIEW_SKILL_DIR=""
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$REVIEW_SKILL_DIR/modes/provision-env.md" || exit $?  # timeout: 10000
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$REVIEW_SKILL_DIR/modes/claim-repro.md"  # timeout: 10000
```

**IMPORTANT**: Replace `$REPORT_DIR`, `$REVIEW_SKILL_DIR`, `$BRANCH`, and `$DATE` with actual literal computed values in every Agent spawn prompt. Do NOT pass as shell variables — agents receive text, not shell context. **Exception — `$RUN_DIR`**: never hand-substitute it; agents self-resolve via `export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"; cat "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}"` per the run-dir preamble in `agent-prompts.md` (eliminates leading-dot transcription slips).

Also substitute the full snapshot `PR_HEAD_SHA` and include the shared read-only/frozen-source preamble in every source-reading prompt, including issue agents, verifiers and the consolidator. Agent 0 alone reads the frozen base SHA instead of the head.

Bind `CONVERSATION_SNAPSHOT` in every dimension prompt and the bridge review from the printed value below. Agent 0's blind solve keeps its base-only inputs.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
if [[ -n "$SNAP_DIR" && -f "$SNAP_DIR/conversation-coverage.txt" ]]; then
    printf 'CONVERSATION_SNAPSHOT=%s\n' "$SNAP_DIR"
else
    printf '%s\n' 'CONVERSATION_SNAPSHOT=unavailable'
fi
```

Template (loaded above). Substitute `<REVIEW_SKILL_DIR>` → `$REVIEW_SKILL_DIR` before using content in spawn prompts. Leave `$RUN_DIR` literal in the prompt text — agents resolve it themselves via the run-dir preamble (`cat "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}"`); the orchestrator must NOT retype the run-dir path.

**Prior resolution propagation**: when the existing-report guard recorded a prior `resolution.jsonl` (`IFS= read -r PRIOR_RESOLUTION < "${TMPDIR:-/tmp}/oss-review-prior-resolution-${CSID}"` non-empty — a re-run after `/oss:resolve` acted on the earlier report), add one line to every dimension-agent prompt and the consolidator prompt: `Prior resolution ledger: <literal path> — one record per earlier finding and resolve run, the last record per finding_id winning (finding_id, title, section, file, line, verdict fixed/rejected/skipped/self-resolved/pending/unverified/already-fixed, sha, why). Match a ledger record to your finding by file and claim, never by id alone: ids hash the earlier run's wording. Confirm "fixed" and "self-resolved" findings are actually fixed at the current head; a record with "shared_with_github": true was folded into a GitHub item, so its verdict covers that combined item, not the finding alone. Historical "rejected" records may include unverifiable claims; new rejected records require affirmative refutation. An "unverified" record keeps its owner/next check open, and "already-fixed" retains the original claim and fix evidence. For every earlier rejected record: re-check it at the current head, report it again when the code still shows the problem, and say what the earlier rejection missed.` The consolidator template turns that line into a `Review Confidence` entry for every prior `rejected` finding it leaves out, so no omission is silent. No ledger → add nothing.

**Codemap context propagation**: rehydrate `codemap_available` from Step 1 persist file, copy staged context into `$RUN_DIR/codemap-context.md`, substitute into every dimension-agent spawn prompt per the rules in the Structural-context block above. Block omitted when `codemap_available=false`.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — run-dir sentinel empty; refusing to copy codemap context to a root-relative path"; exit 1; }
IFS= read -r _PR_TAG < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || _PR_TAG=""
IFS= read -r codemap_available < "${TMPDIR:-/tmp}/oss-review-codemap-available-${_PR_TAG}-${CSID}" 2>/dev/null || codemap_available="false"
# review depth by code path — gates FIX perf+arch skip before ranking; missing sentinel = FULL
IFS= read -r IMPACT_LINE < "${TMPDIR:-/tmp}/oss-review-impact-${_PR_TAG}-${CSID}" 2>/dev/null || IMPACT_LINE="FULL · impact unknown: codemap unavailable"
echo "IMPACT_TIER=${IMPACT_LINE%% *}"
echo "IMPACT=$IMPACT_LINE"
_STRUCTURAL_RECORD="${TMPDIR:-/tmp}/oss-review-codemap-structural-${_PR_TAG}-${CSID}.json"
if [ -s "$_STRUCTURAL_RECORD" ]; then cp "$_STRUCTURAL_RECORD" "$RUN_DIR/codemap-structural-context.json"; fi
IFS= read -r CODEMAP_CONTEXT_STAGE < "${TMPDIR:-/tmp}/oss-review-codemap-context-stage-${_PR_TAG}-${CSID}" 2>/dev/null || CODEMAP_CONTEXT_STAGE=""
if [ "$codemap_available" = "true" ] && [ -n "$CODEMAP_CONTEXT_STAGE" ] && [ -f "$CODEMAP_CONTEXT_STAGE" ]; then
    cp "$CODEMAP_CONTEXT_STAGE" "$RUN_DIR/codemap-context.md"
fi
```

**Health monitoring** (CLAUDE.md §6): per-agent deadlines armed in the launch turn (below), checked by `agent_watch.py` at each wake-up — no checkpoint file, no `find -newer` probe.

**Spawn-count gate — apply before spawning anything.** Follow `agent-resolution.md` §Agent budget (loaded above). Rules, all mandatory:

Two stages, in order — never collapse them:

1. **Scope preselection** (always): scope/mode rules above decide which dimensions are *relevant at all*. A dimension with no changed file in its territory is out here, never comes back, at any flag. Paired dimensions (perf+arch, docs+lint — see agent-prompts.md §Merged spawn units) form one spawn unit: unit survives when either member does, prompt carries only surviving members' instructions.
2. **Relevance ranking** (default only): rank surviving units by evidence — changed files/lines in each unit's territory, what Step 1 pre-classification found, what structural context flagged — spawn top `FANOUT_MAX` (3). **qa-specialist pinned outside cap** — spawns on every CODE PR, except Docs-only mode, including CI-only, docs+CI and CHORE; scope preselection never removes it outside that exception and it never occupies a ranked slot. With `--full` (`FANOUT_CAP=0`) skip this stage, spawn every survivor of stage 1.
   - **Promotion — inside the cap, before ranking.** A surviving unit whose territory holds a promotion trigger is *promoted* and takes a slot ahead of every unpromoted unit. Triggers: docs+lint (or standalone doc-scribe) ← a changed `CHANGELOG`/`CHANGES`/`HISTORY`/`NEWS` file or a changed migration or upgrade guide; sw-engineer ← a changed GitHub Actions file (`.github/workflows/`, `.github/actions/`) in a code lineup, where `oss:cicd-steward` is not spawned — a CI test job goes to the qa-specialist instead, which is pinned outside the cap and takes no slot; perf+arch ← a stated performance claim (PR title, body, commit message or changed changelog line asserting a speed, memory, latency or throughput change). `oss:cicd-steward` is never promoted: it spawns only in CI-only and docs+CI modes, where the lineup has no ranking contest. Name each trigger in the receiving unit's prompt line 1 delta. Rank promoted units among themselves by the same evidence, then fill the remaining slots by ranking. `FANOUT_MAX` and `--full` stay the cost decision: promotion never adds a slot.
   - A promoted unit left without a slot (more promoted units than `FANOUT_MAX`) is an unreviewed dimension, never a silent drop: the consolidator records it as a missing required reviewer (`presence: missing`), so Readiness is `incomplete`. An unpromoted unit dropped by the cap leaves Readiness unchanged and carries the dropped-unit confidence ceiling (`modes/verdict-states.md`).

- More work → give each agent more, never add agents.
- **Spawn fewest that keep each near `AGENT_CALL_BUDGET`** — not the most the cap allows. Small diff → merge surviving units into fewer spawns, **never zero**.
- **Fill-gaps exception**: `FILL_GAPS_MODE=true` → the lineup is exactly the plan's units (`modes/fill-gaps.md` §Step 2) — no ranking, no cap, no auto-pinned qa-specialist; a candidates-only plan spawns zero dimension agents.
- **Diff size never licenses inline review.** ~73-call inline rule covers work-displacement spawns only; review specialists are role-isolated (own system prompt, independent eyes), so it does not apply here. Small diff ≠ low risk: few-line change on hot path often riskiest. Orchestrator never substitutes itself for a ranked unit, pinned qa-specialist, challenger (`CHALLENGE_ENABLED=true`), or Codex (`CODEX_AVAILABLE=1`).
- **Merge before you split**: two dimensions whose files overlap go to one agent, not two.
- Every spawn prompt states budget, requires an envelope even on exhaustion — `partial: true` plus what was finished. An agent stalling past ~60 calls without an envelope forces full disk reconstruction.
- In the launch turn of every fresh review that reaches fan-out, Write the full actual launch lineup once to `$RUN_DIR/lineup.launch.md`, then copy it into the report directory with the fixed parent recovery block in `modes/post-agent.md` before dispatch. It restores both `$REPORT_DIR/lineup.launch.md` and `$REPORT_DIR/lineup.md`. Include one line per scope-preselected unit and every launched review unit, including launches outside the cap. Use `<unit> | spawned | roles: <role>, <role>`, `<unit> | spawned | promoted: <trigger> | roles: <role>, <role>`, `<unit> | promoted-unslotted: <trigger> | roles: <role>, <role>` or `<unit> | dropped`. Record every exact assessment role on each `spawned` row, including each role covered by a merged spawn. Use the same names in the reviewer handoff and in `review-validation.json`. For a `promoted-unslotted` row, list every exact preselected assessment role that would have run. The publication gate compares the report copies and the consolidator discloses units dropped by the cap. Fill-gaps runs use the plan's exact `roles` and write no lineup file.

**Dimension-gated codemap supplement** — after the ranked lineup is decided and when `codemap_available=true`: run the qa block (qa-specialist in lineup) and/or docs block (documentation dimension in lineup — merged lint+docs unit or standalone doc-scribe) from codemap-context.md §Dimension-gated supplement, then re-run the copy block above so `$RUN_DIR/codemap-context.md` carries the supplement. Neither agent in lineup → skip (that is the point: those queries were 57% of battery volume feeding agents the cap usually drops).

**Codemap record** — once, after the last `$RUN_DIR/codemap-context.md` copy (the supplement re-copy when a supplement ran) and after `run_record.py init`: run the loaded `modes/codemap-context.md` §Run record block, codemap unavailable or no supplement included. It writes the `codemap-context` decision (`available`, `impact_tier`, `impact`, supplements). Run it before the launch message.

Launch the bridge review, the issue agent (one spawn for all linked issues), and the review agents ranked under `FANOUT_MAX` in one message batch. When `CODEX_AVAILABLE=1` and DOCS_TYPING_MODE/TESTS_CI_MODE are false, that message also carries `Skill(skill="bridge:review", args="Read-only adversarial review of <REVIEW_TARGET>, using changed files and <RUN_DIR>/codemap-context.md when present. Identify bugs, missed edge cases, and inconsistencies; return every finding with its severity and exact file:line evidence, and do not apply fixes. End the verdict string with one line: source-5-v2 rating: <1-5> — <one-sentence rationale>, where 1 Approve, 2 Minor changes, 3 Major revision, 4 Insufficient but a good initiative, 5 Block.")`. The bridge runs the peer under a fixed output schema, so free text lands only in `verdict` or `details`: the consolidator reads the rating line from `verdict` in `codex-review-reply.json`, never from the transcript. It gives the consolidator a scoped Codex judgment; without it a completed Codex reply is no rating. The `Skill()` call returns bridge instructions, not a running review: run its `bridge_call.py review` command as a background Bash call (`run_in_background: true` — the spawned agents are the independent work bridge:review names), then end the turn. Codex runs read-only and cannot write files, so on that call's exit notification Write its findings (envelope plus the transcript at the artifact path it reports) to `$RUN_DIR/foundry--codex.md` with the Write tool; a failed, timed-out or blocked envelope → write the status and fault there instead, never an empty file. Whenever the call returned a JSON object, also Write the returned JSON object verbatim to `$RUN_DIR/codex-review-reply.json`: Step 4 reads its harness incident to tell a quota stop (`post-agent.md`).

**Gate Codex quota flag.** `GATE_CODEX=quota-blocked` from the Step 1 gate challenger (`acceptance-gate.md`) changes this launch, and Step 4 challenger verifiers then run without Codex (`post-agent.md`):

- No `bridge:review` call, even with `CODEX_AVAILABLE=1`: after a quota stop no Codex call in the same session can succeed.
- Write `$RUN_DIR/foundry--codex.md` as one line ending in a newline, `⊘ codex-blocked:quota — gate challenger's Codex cross-check stopped on quota; bridge review not launched`, so the report says why and Step 4 still finds the stop after a compaction. It gets no watch row: no call runs.

**Bridge absent.** `CODEX_AVAILABLE=0` (the prelude printed `bridge@borda-ai-rig is <status> — skipping co-review`) and DOCS_TYPING_MODE/TESTS_CI_MODE false → Write `$RUN_DIR/foundry--codex.md` as one line ending in a newline, `⊘ codex not run: peer-unavailable — bridge@borda-ai-rig is <status>`. `peer-unavailable` is the bridge's own `confidence_null_reason` for a child that never started, so the consolidator names the missing lane with one code set whether the bridge was absent or could not start. It gets no watch row: no call runs.

Append to the bridge `args` and its resulting review prompt before execution: `Reviewed source: <full PR_HEAD_SHA>. Read repository source with git show <PR_HEAD_SHA>:<path> and search with git grep <pattern> <PR_HEAD_SHA> -- <paths>. Working-tree reads, codemap and targeted tests require a clean checkout whose HEAD equals that SHA immediately before use, and a command that loads or executes PR code (a test, a reproduction probe, an overlay run, a type checker or linter that loads project plugins, a build or a dependency export) also follows <RUN_DIR>/code-clause.txt (absolute path substituted; a missing file means no run); otherwise use frozen Git reads and report execution unavailable. Never edit tracked files or mutate the project environment.` Substitute the snapshot SHA as a literal; `<REVIEW_TARGET>` is that frozen commit, never the invoking branch.

Spawns are background: issue the whole batch in one message, then **end the turn**; follow `<constants>` §Agent health monitoring. Each agent's completion notification wakes the orchestrator; check expected output files then. An agent whose completion or idle notification arrives while its expected output file is still missing is ⏱ `timed_out` at once — never wait on it further, and never leave it for the user to ask about.

Persist the monitor list from the **actual launch batch** — never re-derive it from scope/mode flags (flag-derived lists include ranking-dropped dimensions; the monitor would then wait out a deadline per never-spawned agent). In the same turn as the launch message, use the **Write tool** (the lineup is a ranking decision the shell cannot see) to create `$RUN_DIR/agent-watch-review.tsv`: one row per output file of every agent actually spawned, `<agent name><TAB><absolute output path><TAB>1800` (`AGENT_DEADLINE_S`) — a merged spawn gets one row per file it writes. In the same response also write `$RUN_DIR/.expected-files` exactly as before (one absolute path per line, one line per output file of every agent actually spawned), so the run dir keeps every artifact it always had:

- `$RUN_DIR/foundry--codex.md` — only when the bridge review launched
- `$RUN_DIR/issue-<N>.md` — one per linked issue the issue agent covers
- one `$RUN_DIR/<agent>.md` per spawned review agent — basenames: `foundry--sw-engineer.md`, `foundry--qa-specialist.md`, `foundry--perf-optimizer.md`, `foundry--doc-scribe.md`, `foundry--linting-expert.md`, `foundry--solution-architect.md`, `foundry--challenger.md`, `oss--cicd-steward.md`. For Agent 0 (FEATURE/MIXED only) use the literal `<BLIND_ATTEMPT_OUT>` from `blind-solve.md` in its watch row and keep `$RUN_DIR/foundry--blind-solve.md` as its canonical expected file.

On each wake-up — a completion or idle notification per `<constants>` §Agent health monitoring — run this once before reading any agent output. Match the notification to its exact batch and attempt (`review`, `verify`, `consolidate` or `reply`, with the dispatch's retry suffix when applicable). Require its own rows in the returned JSON. If those rows are absent, stop with a missing watch record for that attempt. Ignore notifications from superseded attempts when deciding the current role's outcome.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — run-dir sentinel empty; agent deadlines cannot be checked"; exit 1; }
python -I "$PLUGIN_ROOT/bin/agent_watch.py" --state-dir "$RUN_DIR"  # timeout: 5000
```

Act on the latest recorded attempt for each role: `done` → consume · `timed_out` → ⏱ now; read any partial file and surface it with ⏱ in the report · rows still open with no notification → end the turn. If the notification arrived while any required file is missing, pass `WATCH_ROLE` with the notified watch-row name to the recorder below. Never omit timed-out agents, and a ⏱ never skips a user question.

**Run record at every wake-up — resume rule.** On entry after a compaction, spawn failure or restart, `check` runs first. Pass → `read` the sections the step needs (`scope`, `roles_spawned`, `roles_returned`, `decisions`); never infer state from report text, branch names, fences or conversation. Fail → stop with the printed reason (`run-record-missing`, `run-record-unreadable`, `run-record-version-unsupported`, `run-record-stale-head`, `run-record-wrong-skill`), tell the user to start a fresh `/oss:review <N>`, never guess. At the start of the recorder Bash call, set `WATCH_BATCH` to the notification's exact batch including its retry suffix when applicable (for example `review-attempt-2`), and `WATCH_ATTEMPT` to its numeric attempt (for example `2`). Pass both in the same call as the fence. Record all watched spawns in dispatch-attempt order, including attempts already settled at the first wake-up. Record a return only when all rows of the role's latest attempt are `done` or `timed_out` (`done` only when all are `done`). A replayed wake-up changes nothing. Recovery of an unfinished spawn allows one re-spawn only after the current attempt is recorded `timed_out`. A completed consolidator with a refused report follows the single shared retry in `post-agent.md` and `fill-gaps.md`.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — run-dir sentinel empty; run record cannot be checked"; exit 1; }
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
_HEAD=$(jq -ber '.headRefOid' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — frozen PR head unavailable; run record cannot be checked"; exit 1; }
python -I "$PLUGIN_ROOT/bin/run_record.py" check --run-dir "$RUN_DIR" --skill review --head "$_HEAD" || { echo "! BLOCKED — run record refused (reason above); start a fresh /oss:review"; exit 1; }  # timeout: 5000
# Review roles recorder: the dispatch batch carries the attempt because TSV rows keep the watcher's three-field format.
_RECORD=$(python -I "$PLUGIN_ROOT/bin/run_record.py" read --run-dir "$RUN_DIR") || exit $?
_WATCH=$(python -I "$PLUGIN_ROOT/bin/agent_watch.py" --state-dir "$RUN_DIR") || { printf '! BLOCKED — agent watch failed: %s\n' "$_WATCH"; exit 1; }  # timeout: 5000
_ATTEMPTS=$(jq -bce --arg batch "${WATCH_BATCH:-}" --arg attempt "${WATCH_ATTEMPT:-}" --arg role "${WATCH_ROLE:-}" '
    [.agents[] | select(.deliverable != "" and (.name | test("^[A-Za-z0-9][A-Za-z0-9._:/-]*$"))) | .attempt = (if (.batch | test("^(review|verify|consolidate|reply)$")) then 1 else (.batch | capture("^(review|verify|consolidate|reply)-attempt-(?<n>[1-9][0-9]*)$") // error("invalid review watch batch") | .n | tonumber) end)]
    | select(any(.[]; .batch == $batch and (.attempt | tostring) == $attempt and ($role == "" or .name == $role)))
    | map(if .batch == $batch and (.attempt | tostring) == $attempt and .name == $role and (.status == "pending" or .status == "awaiting-envelope") then .status = "timed_out" else (.) end)' <<< "$_WATCH") || { printf '! BLOCKED — expected watch batch %s attempt %s has no rows for the requested role\n' "${WATCH_BATCH:-}" "${WATCH_ATTEMPT:-}"; exit 1; }
_SPAWNS=$(jq -bc 'group_by(.attempt)[] | unique_by(.name) | map({role: .name, status: "spawned", attempt})' <<< "$_ATTEMPTS") || exit $?
while IFS= read -r _SPAWN && [ -n "$_SPAWN" ]; do
    printf '%s\n' "$_SPAWN" | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$RUN_DIR" --section roles_spawned --value-stdin || { echo "! BLOCKED — run record refused the spawned roles (reason above)"; exit 1; }  # timeout: 5000
done <<< "$_SPAWNS"
_RETURNS=$(printf '%s\n' "$_ATTEMPTS" "$_RECORD" | jq -bsc '.[1].roles_returned as $saved | [.[0] | group_by(.name)[] | max_by(.attempt).attempt as $attempt | map(select(.attempt == $attempt)) | select(all(.[]; .status == "done" or .status == "timed_out")) | .[0].name as $role | select(all($saved[]; .role != $role or .attempt != $attempt)) | {role: $role, attempt: $attempt, status: (if all(.[]; .status == "done") then "done" else "timed_out" end)}]') || exit $?
[ "$_RETURNS" = '[]' ] || printf '%s\n' "$_RETURNS" | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$RUN_DIR" --section roles_returned --value-stdin || { echo "! BLOCKED — run record refused the returned roles (reason above)"; exit 1; }  # timeout: 5000
```

After all outputs collected (or timed out):

Run **Promote the blind-solve sketch** from `blind-solve.md` if its latest attempt returned `done` and the sketch passed validation.

Agent phase reports must be written to the run-dir before this refresh.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
ls "$RUN_DIR/"*.md 2>/dev/null || echo "⚠ No agent output files found in $RUN_DIR — check that $RUN_DIR was expanded correctly in spawn prompts"
# boundary1: post-fanout, pre-consolidation (compaction-contract.md §Lifecycle)
IFS= read -r _RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || _RUN_DIR=""
IFS= read -r _PR_TAG < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || _PR_TAG="unknown"
IFS= read -r _REPORT_DIR < "${TMPDIR:-/tmp}/oss-review-report-dir-${CSID}" 2>/dev/null || _REPORT_DIR=""
_FINDING_FILES=$(ls "$_RUN_DIR/"*.md 2>/dev/null | tr '\n' ' ' | sed 's/ *$//')
_PRESERVE="run-dir=$_RUN_DIR, report-dir=$_REPORT_DIR, pr=$_PR_TAG, finding-files=$_FINDING_FILES"
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --keep-sentinel oss-review-keep-items "oss:review" "consolidation (after parallel review-agent fan-out)" "$_RUN_DIR" "$_PRESERVE" "resume: re-cat own agent-resolution.md and file-handoff-protocol.md; consolidate findings → final report (→ draft --reply if reply-mode)" -- calls_ahead=20 "drop=expanded review findings"  # timeout: 5000
IFS= read -r _OSS_SHARED < "${TMPDIR:-/tmp}/review-oss-shared-${CSID}" 2>/dev/null || _OSS_SHARED=""
python -I "$PLUGIN_ROOT/bin/compaction_boundary.py" "$_OSS_SHARED"
```

Follow the printed Boundary step before consolidation. Step 3 checks already issued on Step 2 wake-ups are unaffected. Reports are the preserved finding files in the run directory.

**Gap ledger preparation** — run before consolidation, including fill-gaps runs with no dimension watch file. The helper treats an absent review watch as an empty dimension batch.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" || exit 1
IFS= read -r _PR_TAG < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" || exit 1
IFS= read -r _REPORT_DIR < "${TMPDIR:-/tmp}/oss-review-report-dir-${CSID}" || exit 1
[[ -n "$_RUN_DIR" && -n "$_REPORT_DIR" ]] || exit 1
IFS= read -r _SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || _SNAP_DIR=""
_PR_URL=$(jq -r '.url // empty' "$_SNAP_DIR/pr-meta.json" 2>/dev/null)
python -I "$PLUGIN_ROOT/bin/gap_emit.py" prepare --kind review --dir "$_REPORT_DIR" --plugin-root "$PLUGIN_ROOT" --pr "$_PR_TAG" --pr-url "$_PR_URL" --head-file "$_REPORT_DIR/head-sha.txt" --watch "$_RUN_DIR/agent-watch-review.tsv"  # timeout: 105000
```

The `GAP_*` lines are saved to `$REPORT_DIR/gap-prepare.txt` for the consolidator, which stages and appends this run's gap records. A `⚠ GAP_LEDGER=unavailable` line never stops the run.
