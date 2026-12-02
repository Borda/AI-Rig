# Gap ledger

<!-- file: gap-ledger.md — consumers: bin/gap_ledger.py (schema owner, byte-identical copies in cc_oss bin/ and codex-rig shared/) and bin/gap_rollup.py (foundry only) implement this contract; review, resolve and remediate gap emitters load their own plugin's copy (cc_oss: foundry--gap-ledger.md). Canonical here; propagate_shared.py keeps the copy byte-identical. -->

Every review, resolve or remediate run records its coverage gaps and limitations in `gaps.jsonl` in its durable directory (Codex run directory, Claude review or resolve report directory). Writers use `gap-ledger` version 2, one JSON object per gap. The historical version 1 reader preserves existing events. Historical hardware events have no structured probe and require a fresh observation before carry. The ledger counts gaps across runs by repository, pull request or head, and ID.

## Record

Run `gap_ledger.py schema` for the exact key lists and closed value sets.

- `id`: stable kebab-case gap identity. Use the canonical table for known gaps. For uncatalogued gaps, reuse an established ID when available. Codex free text falls back to a word stem plus the existing digest.
- `class`, with its usual `owner`:

| `class` | Meaning | Usual `owner` |
| -- | -- | -- |
| `process` | the workflow lost, mislabelled or never produced its own evidence | `workflow` |
| `environment-provisionable` | a package still missing after provisioning failed, or a hook cache or index problem | `workflow` |
| `hardware-absent` | a hardware class this host lacks; needs `hardware_class` and the exact `reason` | `host` |
| `project` | a repository property: base-branch CI, CLA, hosted checks | `maintainer` |
| `contribution` | a property of the contribution: fork code policy | `contributor` |
| `human-decision` | the user's explicit choice: a skipped push, a gate cut on request | `user` |

- `summary`, `closable_by` (the action or condition that closes it), `evidence` (path relative to the run or repository).
- `subject`: `repo` (`owner/name`, compared case-insensitively; emitters store it case-folded), `pr` (number or null), `head` (commit), optional `ref`.
- `run`: `run_id`, `kind` (`review`, `resolve`, `remediate`), `harness` (`claude`, `codex`), `plugin`, `plugin_version` (the installed version that ran, not the repository's), `route`.
- `route`: `direct` (independent reviewers dispatched from the frozen schedule, including Claude agent spawns), `paged` (historical paged or batched dispatch), `serial-fallback` (parent-only review), `parent-substitute` (a direct or paged run where the parent covered at least one required role), `none` (no reviewer dispatched).
- `deduction`: the gap's `(-0.NN)` share of the confidence shortfall, or null.
- `host_class` is required for hardware gaps and consists only of the observing host's OS and architecture. Separate machines with the same OS and architecture share a host class.
- Optional `status: closed` retracts an earlier record of the same `id` in the same run; readers take the last record per `id`.

Never record as a gap: the host operating system or a single Python version (facts, not gaps); a missing Python package before trying to provision it in an ephemeral environment outside the reviewed repository; a closure note (gap fixed, check rerun clean).

An open `hardware-absent` event includes an `absence` object with `resource_class` matching `hardware_class`, a positive integer `requested_count`, a nonnegative integer `found_count`, an admitted `probe_kind` for that resource class, and `cause_class: physical-absence`. Class absence requires a count of zero. For `multi-gpu`, the request is at least two GPUs and absence means the host has zero or one GPU. When two or more GPUs are present but the request exceeds the inventory, record the shortfall as unproven coverage.

| Resource class | Admitted probe kinds |
| -- | -- |
| `cuda`, `tensorrt`, `rocm`, `xpu`, `tpu`, `npu`, `multi-gpu` | `pci-listing`, `system-inventory` |
| `mps` | `system-inventory` |

Use a current driver-independent host inventory that can distinguish absent hardware from an unusable driver, toolkit, package, build, container or execution environment. Include its output in the record's evidence artifact. A zero from a vendor SMI tool (`nvidia-smi`, `amd-smi`, `rocm-smi` or `xpu-smi`) may reflect an unusable driver. New hardware events require one of the listed kinds. The ledger refuses library runtime counts and free-text commands. Archived SMI events remain readable. A prose-only claim stays an unproven coverage gap with its deduction. A closure retracts an earlier event and can reuse its evidence, with the `absence` field omitted if the earlier probe kind is no longer admitted.

For Codex, attach the same `absence` object to the item in `metadata.confidence_gap_closures` whose `gap` is the exact current confidence line. Run the scoring preparation command before choosing a waiver so promotion records the deduction or waiver chosen against that capture.

## Canonical gap IDs

Use `gap_ledger.py lookup <id>` for the canonical class and owner. Normalize qualifiers to kebab case. Keep the original gate or confidence detail in the summary and evidence.

| ID | Class | Owner | Evidence and Codex counterpart |
| -- | -- | -- | -- |
| `<class>-absent` | `hardware-absent` | `host` | An observed absence from the closed hardware set in `schema`, such as a host without CUDA hardware. |
| `provisioning-failed-<package>` | `environment-provisionable` | `workflow` | A failed package provisioning attempt or a package still missing on the provisioned rerun. Use the distribution, for example `opencv-python` for `cv2`. Codex maps known imports and falls back to the module name. |
| `provisioning-not-attempted-<gate>` | `process` | `workflow` | A required-dependency gate ran and failed without package provisioning. The gap identifies the skipped workflow step by gate. |
| `pr-code-not-executed` | `process` | `workflow` | PR code was not executed. Includes Codex's former `gate-<gate>-sandbox-refused` and `gate-refusal-<source-cause>`. Preserve the cause in the summary. |
| `readiness-incomplete` | `process` | `workflow` | Verification readiness is incomplete or blocked, including the Codex review validation field. |
| `unreviewed-dimension-<unit>` | `process` | `workflow` | A required review dimension was omitted. Use the unit named in `Unreviewed dimension: <unit>`. |
| `full-suite-not-run` | `process` | `workflow` | The full suite was not run and required coverage is missing. A zero-weight scope note is excluded. |
| `push-not-landed` | `process` | `workflow` | A required or attempted push did not land. A user-declined push is excluded. |
| `codex-co-review-<reason>` | `process` | `workflow` | Explicitly absent Codex co-review. Use the recorded reason code, for example `Codex co-review absent: quota-exhausted`. |
| `gate-<gate>-hook-cache-unwritable` | `environment-provisionable` | `workflow` | A provisioned hook cache still cannot be written. |
| `gate-<gate>-network-unavailable` | `environment-provisionable` | `workflow` | A gate reports unavailable network access. |
| `gate-<gate>-loopback-bind-blocked` | `process` | `workflow` | A gate cannot bind a required loopback socket. |
| `gate-<gate>-timeout` | `process` | `workflow` | A gate exceeds its timeout. |
| `gate-<gate>-missing-command` | `process` | `workflow` | A required gate executable is missing. |
| `gate-<gate>-import-origin-unproven` | `process` | `workflow` | A gate cannot prove imports came from the reviewed checkout. |
| `implementation-challenge-not-run` | `process` | `workflow` | The bounded independent challenge of an implemented change did not run: approval denied, route unavailable or user declined. A deducted confidence gap, never a zero-deduction known limit, never a blocker. Codex lines start with the literal ID. |

For Codex, a rerun with `project_env` establishes that provisioning was attempted. Set `gate_env_provision.py apply --out` to a result path in the run directory. Apply retains `gate-provisioning.json` beside that result so the ledger can detect an apply failure before a rerun.

## Append

Write the records, one JSON object per line, to `<RUN_DIR>/gaps.jsonl.rec` with the Write tool (parallel writers: `gaps.jsonl.<writer>.rec`), then run the consumer's fixed block calling `python -I "$PLUGIN_ROOT/bin/gap_ledger.py" append "$RUN_DIR/gaps.jsonl"`, with `RUN_DIR` read back from the skill's sentinel. The helper validates the extended ledger, appends and deletes the staged files; on exit 1 nothing is appended and the staged file stays for correction. Never `append_ledger.py` for this ledger.

Codex promotion stages and appends through the same schema helper in-process.

## Carry forward

A rerun on the same repository, pull request and head, with the same run kind, plugin and plugin version, carries the earlier run's open gaps instead of re-deriving them: write `{"subject": …, "run": …}` for the new run to a file, then run `gap_ledger.py carry --from <prior>/gaps.jsonl --identity <file> "$RUN_DIR/gaps.jsonl"`. Each carried record keeps the earlier `id` and names the earlier run in `carried_from`. Hardware gaps carry only on the same recorded host class. A known limit carries only while `--known-limits` of the same repository still lists it; otherwise it is not carried and this run records it fresh with its own deduction. Exit 3 means the run identity differs. Derive this run's gaps fresh.

## Known limits

`.notes/known-limits.json` in the reviewed repository uses `known-limits` version 1. Each `limits` entry requires the canonical `id`, `class: hardware-absent`, `hardware_class`, exact `reason` and `host_class` with `os` and `architecture`. The reason must describe physical absence and cannot name a provisioning cause. `gap_ledger.py limits <file>` validates the file.

A maintainer can edit the registry. Automatic registration is opt-in via `gap_emit.py append --register-known-limits` and applies only to the latest open, fresh, unwaived observation for each ID in the appended batch. The first observation retains its deduction. A later structured observation can use the registered display reason and `known_limit: true` without a deduction when the repository, resource class, ID, OS and architecture match. A provisioning cause in the observation bars registration and waiver matching. Codex uses the scoring snapshot to preserve a run's recorded waiver. Promotion leaves the live registry untouched. A registration lock left by a writer that died is removed once it is 10 minutes old.

Validation and rollup check the latest open claim against the live registry, even when Codex promotion recorded the waiver from its scoring snapshot. Append validates the whole ledger structure and verifies newly staged waiver claims. In Claude staging and Codex promotion, an open hardware event with a zero or null deduction claims a waiver. Codex promotion names an unverified claim in its `notes` and preserves the report's deduction without marking the ledger event as a verified waiver. Removing a registry entry leaves earlier events readable and allows later closure. Carry rechecks earlier waivers and preserves earlier deductions. If the registry no longer supports a prior waiver, record a fresh observation with this run's deduction. The historical reader verifies a recorded waiver by exact registry identity and reason while the claim is open.

## Rollup

`gap_rollup.py <roots…> [--known-limits <file> …] [--format markdown|json] [--output <sidecar>]` finds every `gaps.jsonl` under the roots and reports distinct gaps by repository, subject and ID, carried entries, known limits by repository and host class, and runs by harness, plugin version and route. Rollup uses one authoritative registry per repository. The first root supplies the live `.notes/known-limits.json`. Later roots contribute run evidence only, so an archived root's registry cannot revive a revoked waiver. For repositories without a valid live registry, supply `--known-limits` in precedence order. The first valid registry for each repository wins, including an empty registry after revocation. A `known_limit` claim unsupported by the selected registry counts as an ordinary gap and is named under unverified known-limit claims. Invalid ledgers and unavailable explicit roots appear in the skipped list with a reason. Incomplete runs include Codex stubs without a promoted result, Claude review directories without a final report, and Claude resolve directories with a stub or missing report.
