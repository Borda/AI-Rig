<!-- file: upgrade-capability-ab.md — consumers: modes/upgrade.md (Phase 4) -->

Each **capability** proposal (max 3), in sequence:

Resolve `TARGET_FILE` to the existing agent source under `plugins/` before calibration; unresolved target → reject the proposal without editing or falling back to an installed agent. Run the Proposal snapshots block with `kind=capability`, `action=snapshot` before any edit. Allocate a fresh `TIMESTAMP` and distinct before/after run slugs per proposal; never reuse an existing calibration directory.

**Step a — Baseline calibration**: Load the calibrate pipeline template via Bash (not the Read tool — Bash grant is version-proof). The last printed line is the current problem-set version, a calibrate `SKILL.md` constant the template only refers to:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/load_mode.py" calibrate templates pipeline-prompt.md --fallback-source || exit $?  # timeout: 5000
grep '^- PROBLEM_SET_VERSION: ' "$PLUGIN_ROOT/skills/calibrate/SKILL.md" || { echo "! BLOCKED — PROBLEM_SET_VERSION not found in calibrate SKILL.md; no baseline without it"; exit 1; }
```

Spawn `general-purpose` subagent with that template, target agent name, domain, N=3, MODE=fast, AB_MODE=false, LOCAL_MODE=true, TARGET_SOURCE_PATH=the proposal's resolved `TARGET_FILE` (the pipeline aborts in local mode without it), explicit TIMESTAMP, TARGET_LABEL=the plugin-prefixed target agent name, PROBLEM_SET_VERSION=the value the block printed last, and RUN_SLUG=`upgrade-<proposal>-before`. Require its resolved TARGET_FILE to equal the proposal's source path and record the path and source digest in the run evidence. A missing target, incomplete verdict or nonnumeric recall/F1 rejects the proposal before editing. Capture `recall_before` and `f1_before` from returned JSON.

**Step b — Apply change**: Edit target agent source file (`plugins/<plugin>/agents/<name>.md`) per proposal spec, then run the Proposal snapshots block with `action=record-edited` immediately.

**Step c — Post calibration**: Before dispatch, copy the baseline's fixed problems and ground truth with the block below. Spawn the same pipeline subagent with LOCAL_MODE=true and identical target, TARGET_SOURCE_PATH, domain, N, MODE, AB_MODE, TIMESTAMP, TARGET_LABEL and PROBLEM_SET_VERSION, but RUN_SLUG=`upgrade-<proposal>-after`, plus the caller inputs START_PHASE=2 and PROBLEMS_PATH=`<before_dir>/problems.json` as a literal path. After its pre-flight resolves the same edited TARGET_FILE, start at Phase 2, skipping Phases 1a–1c entirely: the template restages and revalidates that set over the copied problems.json (same records, bytes may differ), without regeneration or reselection. Record the edited source digest. An unresolved target, failed copy, incomplete verdict or nonnumeric metric rejects the proposal and restores the snapshot under Step d's restoration rule. Capture `recall_after` and `f1_after`.

Write `<RUN_DIR>/upgrade/calibration-state.json` with literal `before_dir` = `.reports/calibrate/<TIMESTAMP>/upgrade-<proposal>-before/` and `after_dir` = `.reports/calibrate/<TIMESTAMP>/upgrade-<proposal>-after/`, then run:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/audit-state-${CSID}/upgrade-run-dir" || exit 1
python -I - "$RUN_DIR" <<'PY'
import json
import shutil
import sys
from pathlib import Path

state = json.loads((Path(sys.argv[1]) / "upgrade/calibration-state.json").read_text(encoding="utf-8"))
source = Path(state["before_dir"]) / "problems.json"
expected = source.read_bytes()
json.loads(expected)
after = Path(state["after_dir"])
after.mkdir(parents=True, exist_ok=False)
shutil.copyfile(source, after / "problems.json")
if (after / "problems.json").read_bytes() != expected:
    raise SystemExit("Problem-set copy mismatch: reject proposal")
print("Copied baseline problems; start after arm at Phase 2")
PY
```

**Step d — Decision**:

- `Δrecall = recall_after − recall_before`
- `ΔF1 = f1_after − f1_before`
- Noise floor 0.05 — calibrate's `no-lift` band (`templates/pipeline-prompt.md` A/B verdict); one N=3 baseline cannot separate a smaller delta from run-to-run noise
- **Accept** (✓) if Δrecall ≥ 0 AND ΔF1 ≥ 0 AND (Δrecall ≥ 0.05 OR ΔF1 ≥ 0.05) → keep change
- **Revert** (✗) if either delta negative, or both below the noise floor (`no measurable lift`) → run the Proposal snapshots block with `action=restore`, record deltas. Restore only while the source still equals this proposal's post-edit bytes; concurrent changes require reconciliation, never overwrite them.
