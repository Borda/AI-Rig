# Phase 5 — Verify metric — run/SKILL.md sidecar

Loaded by the main iteration loop (Phase 5 step) in `run/SKILL.md`.

## Phase 5 — Verify metric

Reload the verify timeout first (R2 shell vars do not survive); use the printed number as the Bash tool `timeout` below:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r VERIFY_TIMEOUT_MS < "${TMPDIR:-/tmp}/research-run-verify-timeout-ms-${CSID}" 2>/dev/null || VERIFY_TIMEOUT_MS=""
[ -n "$VERIFY_TIMEOUT_MS" ] || { echo "! BLOCKED — R2 verify-timeout sentinel missing"; exit 1; }
echo "VERIFY_TIMEOUT_MS=$VERIFY_TIMEOUT_MS"
```

**If `sandbox_mode = "docker"`**:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — Phase 5: run-id sentinel missing"; exit 1; }
IFS= read -r VERIFY_TIMEOUT_MS < "${TMPDIR:-/tmp}/research-run-verify-timeout-ms-${CSID}" 2>/dev/null || VERIFY_TIMEOUT_MS=""
[ -n "$VERIFY_TIMEOUT_MS" ] || { echo "! BLOCKED — R2 verify-timeout sentinel missing"; exit 1; }
IFS= read -r _CFG_NET < "${TMPDIR:-/tmp}/research-run-sandbox-network-${CSID}" 2>/dev/null || _CFG_NET=""
_CFG_NET="${_CFG_NET:-none}"
SANDBOX_NETWORK="${SANDBOX_NETWORK:-$_CFG_NET}" SANDBOX_TIMEOUT_SEC="$((VERIFY_TIMEOUT_MS / 1000))" python -I "$PLUGIN_ROOT/bin/docker_sandbox_run.py" --mode verify --state-json ".experiments/state/$RUN_ID/state.json" --kind metric
```

The wrapper reads `config.metric_cmd` itself: an unreadable `state.json` or a missing or unusable command (a NUL character, text that cannot be encoded) exits 2 with a `docker_sandbox_run.py: state command …` diagnostic, which stops as `! BLOCKED` (R2 check 3), never as a rejected command or a failed metric: revert nothing, the iteration was not measured. Wrapper mounts project read-only, `.experiments` read-write, runs under `python:3.11-slim` with read-only rootfs, dropped Linux caps, `no-new-privileges` (network via `SANDBOX_NETWORK`, default `none`). In-container quotas `--cpus 2 --memory 2g --pids-limit 512` (override via `SANDBOX_CPUS` / `SANDBOX_MEMORY` / `SANDBOX_PIDS_LIMIT`; loosen or tighten, never disable); host-side kill uses the persisted metric timeout through `SANDBOX_TIMEOUT_SEC`. Each call starts a fresh container. Use Bash tool `timeout` parameter (not shell `timeout`): `timeout: $VERIFY_TIMEOUT_MS`, plus 30 seconds for Docker cleanup; the metric's execution cap stays unchanged.

**If `compute = jobs`** (check first: `sandbox_mode` stays `"local"`): `modes/jobs-setup.md` §Measure — one rented job runs all `metric_repeats` runs and the guard on the experiment commit, so Phase 6 reads its `GUARD_EXIT=` and runs no second job. Use each run's `EXIT=` and whole `OUT=` file as below; exit 0 and a finite float are required.

**If `compute = colab`** (check first: Colab keeps `sandbox_mode = "local"`): `modes/colab-setup.md` §Batch steps 1–4 — `up`, `sync` of the experiment commit, `setup`, then one metric job running all `metric_repeats` runs, each under the remote limit `metric_timeout_sec`. Docker is never used (`--colab` + `--compute=docker` conflict caught at R2). `up` verifies the allocated hardware and `sync` deploys the exact commit, so no identity cell is needed. Use each run's `exit` and whole saved stdout (`run<k>.out` under `LOGS=`, per Batch step 4), never the call's success: `TIMED_OUT>0` alone routes to the timeout block below; a missing result is infrastructure (`modes/colab-setup.md` §Failures), never an outcome.

**If `sandbox_mode = "local"`** (not Colab): Run `metric_cmd` via Bash (`timeout: $VERIFY_TIMEOUT_MS`). Not shell `timeout`. Different CWD → separate `cd <path>` call first. Complex metric parsing → write parser to `.experiments/state/<run-id>/scripts/parse-metric-<i>.py`, run with `python <path>` — no inline one-liner.

**`metric_repeats` = 1** (default) — require exit 0 and a finite float from the configured metric output, not a stray number in a traceback or diagnostic. Any non-zero exit fails even when stdout contains a float, matching judge, repeated runs and fortify. A crash, missing float, or non-finite value is `metric-failed`: run the revert block below, record `status: reverted`, `metric: null`, and decision `metric-failed`; skip Phases 6–7 and continue at Phase 7a, then Phase 8. Never compare a failed measurement with `best_metric`. Timeout keeps the `status: timeout` handling below; Docker wrapper exit 2 follows R2's unsupported-command stop. R2's precondition probe instead shows the failed output and stops — no iteration exists to revert.

**`metric_repeats` > 1** (state.json `config`) — local/Docker: run the route above that many times, each run its own call under `timeout: $VERIFY_TIMEOUT_MS`; never one call looping over runs, which would squeeze every run into one timeout. After each run Write one line `{"iteration":<I>,"metric":<float or null>,"exit":<code>}` to `.experiments/state/<run-id>/metric-runs.jsonl.rec` with the Write tool (`<I>` = the `iteration=` Phase 0 printed), then run the block below. Colab: the one metric job already ran every run, each under its own remote limit (`metric_repeats` × `metric_timeout_sec` ≤ 480 s); Write all its rows in run order to that `.rec` in one Write, then run the block once. A row `{"iteration": N, "restart": true}` (resume re-measure, `modes/resume.md`) is a restart marker, never a run: `status` counts only N's runs after it.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
IFS= read -r I < "${TMPDIR:-/tmp}/research-run-iter-${CSID}" 2>/dev/null || I=""
[ -n "$RUN_ID" ] && [ -n "$I" ] || { echo "! BLOCKED — Phase 5: run-id or iteration sentinel missing; metric-runs.jsonl.rec left in place"; exit 1; }
python -I "$PLUGIN_ROOT/bin/append_ledger.py" ".experiments/state/$RUN_ID/metric-runs.jsonl"  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/run_metric_stats.py" status ".experiments/state/$RUN_ID" --iteration "$I"  # timeout: 5000
```

| Marker | Next |
| -- | -- |
| `RUN_METRIC_NEXT_RUN=<k>` | run `metric_cmd` again |
| `RUN_METRIC_DONE=1 … mean=… sigma=…` | Phase 6; this iteration's metric is `mean` |
| `RUN_METRIC_FAILED=1` | no usable measurement: run the revert block below, `status: reverted`, decision `metric run <k> failed`; skip Phases 6–7 |

The ledger, never memory, is the cursor: after a compaction between runs, `status` names the next run. A Colab block is appended whole, so it is never partial.

Timeout expires (Colab: the metric job printed `TIMED_OUT>0`) → append `status: timeout`, then revert only if not already reverted this iteration (same script as SKILL.md §Phase 7 double-revert guard):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r I < "${TMPDIR:-/tmp}/research-run-iter-${CSID}" 2>/dev/null || I=""  # written by run Phase 0
python -I "$PLUGIN_ROOT/bin/revert_iteration_commit.py" --iteration "$I" --phase 5  # timeout: 15000 — reverts HEAD only if its subject starts with `experiment(optimize/i${I}):` (revert subjects embed the original, so never a substring match); unset $I → ! BLOCKED, exit 1
```

Colab: after the metric outcome, run the guard job (Phase 6) only for a usable metric; every path ends with `modes/colab-setup.md` §Batch step 6 (release).

Continue loop.
