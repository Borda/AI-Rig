# Codex Rig — operations

[📖 Codex Rig README](../README.md)

Calibration, hooks, update and reinstall, experimental agent shims and lifecycle safety limits. Most of this is housekeeping you'll touch rarely, so skim the headings and come back when you need one.

## 🎚️ Calibration

| At a glance |  |
| -- | -- |
| Use when | Checking instruction quality of packaged skills, role cards and shared contracts |
| Invocation | Packaged `runtime/calibration/run.py` launcher |
| Produces | Compact failure artifacts under the run output |

Run the packaged launcher from the resolved installed plugin root (`PLUGIN_ROOT` below; substitute its absolute path):

```bash
"PLUGIN_ROOT/bin/python" "PLUGIN_ROOT/runtime/calibration/run.py" --layout plugin --root .
```

> [!NOTE]
>
> On native Windows, use `PLUGIN_ROOT/bin/python.cmd`; quote resolved paths for the host shell (PowerShell requires `&` before a quoted executable).

- Plugin layout discovers package assets from the runner's own location; `--root` controls report output and Git context.
- Live classification tasks use disposable temporary workspaces.
- Tool-use tasks use prepared fixture workspaces under the run output.

What it checks and what it does not prove:

- It validates packaged skills, role cards, shared contracts, behavior fixtures, accepted routing evidence, confidence scoring, and known workflow leaks, and checks that all fifteen roles have a distinct related task cue in their `Trigger` lines.
- Calibration measures instruction quality against synthetic cases; it is not evidence that any individual run is correct, and live use requires live observations.
- The offline CI harness:
  - shadows network and LLM commands;
  - uses isolated home;
  - writes compact failure artifacts without contacting an LLM.
- Paid live A/B calibration is separate, explicit, and never implied by offline result.

## 🩺 Hooks

Two hooks ship with the plugin:

| Hook | Purpose |
| -- | -- |
| [`session_start.py`](../hooks/session_start.py) | Supplies the reply style on session start and runs the health diagnostic on startup and resume. |
| [`review_stop.py`](../hooks/review_stop.py) | Advisory Stop hook for unfinished review or remediation, with a bounded follow-up for a recovered PR slot. |

Both are registered in [`hooks/hooks.json`](../hooks/hooks.json).

- During `+review`, the Stop hook uses the matching remediation start receipt and PR claim to recognize an unfinished review before the delivery worktree exists.
- If grouped setup commands hide those receipts, a successful direct review collection and a matching promoted `review-entry.json` can still trigger one reminder. The agent must verify the original request, PR and checkout claims before resuming. Only an explicit `+review` request permits returning the review to remediation.
- A pending user decision still pauses the workflow.

`hooks/hooks.json` defines a read-only diagnostic for `startup` and `resume`:

- It runs the same shim doctor used by the manager, and installs, updates and removes nothing.
- It warns when the managed `CODEX_HOME/AGENTS.md` block names another Codex Rig root than the running plugin.
- An invalid event or unverifiable plugin root produces a warning and omits reply guidance for that event.
- A shim doctor failure leaves reply guidance available.
- Direct installs rely on the trusted hook for ordinary conversations.
- Managed installs also load the reply style from the installed global instructions.

> [!IMPORTANT]
>
> Review the hook command before trusting it.

<a id="-update-or-reinstall"></a>

## ⬆️ Update or reinstall

| At a glance |  |
| -- | -- |
| Use when | Refreshing or reinstalling the plugin after an upgrade |
| Invocation | `$codex-rig:sync` or the `codex plugin` CLI commands below |
| Then | Start a fresh Codex session |

Use bundled `$codex-rig:sync` workflow for dry-run state report and approval-gated refresh, or run supported CLI commands directly:

```bash
codex plugin marketplace upgrade borda-ai-rig
codex plugin add codex-rig@borda-ai-rig
codex plugin add bridge@borda-ai-rig
```

> [!NOTE]
>
> A session opened before an upgrade may still have a hook registered against a retired version directory. If that launcher is missing, open a fresh Codex session and resume the retained run through its normal entry point.

A direct update installs a new versioned cache directory but leaves an existing managed global-instructions block naming the previous version's `PLUGIN_ROOT`.

If you installed that block (repository sync or explicit setup), re-render it from the newly installed package:

- Its packaged `shared/<file>` pointers otherwise read the old package or a removed one.
- The root defaults to the package containing `--source`, so no `--plugin-root` is needed.

```bash
<installed-codex-rig-cache-root>/bin/python <installed-codex-rig-cache-root>/scripts/install_global_agents.py \
    --source <installed-codex-rig-cache-root>/assets/AGENTS.md --codex-home <CODEX_HOME>
```

- `<installed-codex-rig-cache-root>` is `<CODEX_HOME>/plugins/cache/borda-ai-rig/codex-rig/<version>` for the version `codex plugin list` reports; on native Windows run `bin\python.cmd`.
- Pass `--plugin-root <installed-codex-rig-cache-root>` only when `--source` points elsewhere, such as a marketplace checkout. `$codex-rig:sync` refresh does this step itself.
- Then start a fresh Codex session.
- Direct plugin installation does not install the managed Codex-home `github-read` profile; run explicit setup or repository sync for other projects. This checkout defines its own opt-in profile; select either profile only for a session that needs it.
- Use manager's authenticated `remove` action to clean prior development shims; new installation remains platform-blocked.

Repository sync never restores legacy `.codex/` tree.

When Codex scope is active, root `make sync-codex`:

- installs or updates public Codex plugins, the authenticated Codex Rig block, and the opt-in `github-read` permission profile;
- projects repository model defaults, workflow approval policy, and personal policy;
- supplies no direct-script flags, so it always projects `model`, `review_model`, workflow approval policy, and the personal-policy block together.
- The direct script's `--no-codex-global-agents` opt-out leaves `AGENTS.md` unchanged but does not skip profile installation.
- Start a fresh opted-in session after sync when GitHub access is needed.

> [!WARNING]
>
> **Legacy copy cleanup:** older `sync.sh` versions (the script has since been retired and its logic folded into the root `Makefile`) copied AI-Rig files into `~/.codex/` without a durable per-file ownership marker, so Codex Rig does not delete them automatically.
>
> - Before manual cleanup, back up home, distinguish AI-Rig copies from user-owned modifications, and remove only files whose ownership you can establish.
> - An old home copy can otherwise expose duplicate unnamespaced skills or stale named-agent registrations beside plugin.

## 🧪 Experimental agent shims

| At a glance |  |
| -- | -- |
| Use when | Diagnosing or removing prior development shim installations |
| Invocation | `$codex-rig:agent-shims` with exactly one action |
| Limit | New installation is platform-blocked |

The manager diagnoses prior development installations and safely removes authenticated standalone TOML files.

> [!WARNING]
>
> New installation is platform-blocked because current collaboration tooling does not expose verifiable custom-agent selector. Do not infer selection from matching task name, child path, or file name.

Invoke exactly one action:

```text
$codex-rig:agent-shims doctor
$codex-rig:agent-shims status
$codex-rig:agent-shims install
$codex-rig:agent-shims remove
```

- `doctor`: read-only runtime, active-package, manifest, helper, role-card, and filesystem checks.
- `status`: read-only installed-roster, lifecycle-state, target, and recovery summary.
- `install`: report platform block without creating or relinking files.
- `remove`: plan removal of intact, authenticated Codex Rig shims. No prefix-based cleanup.

`doctor` and `status` are read-only on Windows, macOS, and Linux. A blocked result names failed check and required invariant; it does not authorize repair.

Prior lifecycle files use authenticated names such as `codex-rig-linting-expert.toml`.

- `remove` prints exact target root, operations, and SHA-256 approval digest. Review displayed plan, then type that exact digest only after explicit approval.
- Wrong or missing digest causes cancellation without authorized writes.
- Interrupted recognized transactions use a separate recovery digest; use `remove` to recover them, then repeat the original action.
- Blocked `install` never enters recovery or mutation planning.

## 🧭 Lifecycle safety limits

- Foreign or marker-only `codex-rig-*.toml` files are never adopted, overwritten, or removed.
- Modified managed shims, concurrent drift, unsafe links/nodes, ambiguous package selection, or changed runtime binaries block mutation.
- Missing, malformed, oversized, aliased, or identity-inconsistent lifecycle state blocks cleanup. Manual evidence recovery is required.
- Only one exact recognized interrupted transaction can be recovered. Unknown, conflicting, or multiple residue remains blocked.
- The manager owns only its authenticated roster and state under current user's Codex home; it never cleans unrelated agents.
- Thin shims require active compatible plugin cache. Offline cached use may work; update, reinstall, and active-package validation depend on Codex CLI state.
- Hook trust, plugin install, shim install, and shim removal are separate lifecycle decisions.
- The `github-read` profile extends `:workspace` and allows GitHub-domain network traffic through the proxy; it does not enforce HTTP methods. Host restrictions still apply.
- Plugin removal does not edit `$CODEX_HOME/AGENTS.md` or clear the sync-installed `github-read` profile; managed state remains until explicitly removed.
- A successful shim transaction proves file ownership and link integrity, not runtime profile selection.
- Native Windows and network/distributed filesystems are unsupported for shim mutation. Windows workflows, package verification, sync, hooks, and read-only shim inventory remain supported.

<a id="-uninstall-and-cleanup"></a>

## ⬇️ Uninstall and cleanup

| At a glance |  |
| -- | -- |
| Use when | Removing Codex Rig, in the branch that matches how you installed it |
| Order | Cleanup first while the package is installed, then plugin removal, then a fresh session |

Choose one or more branches. Run `$codex-rig:agent-shims doctor` first when you are unsure whether a branch applies.

1. **Direct marketplace install.** Run `codex plugin remove codex-rig@borda-ai-rig` and start a fresh Codex session. This leaves no managed state to clear unless you also used branch 2 or 3.
2. **Managed installation** (repository `make sync-codex` or explicit setup).
   1. While the installed package is still available, run the explicit `sync_codex.py clear` action. It removes the managed plugins, the authenticated global-instructions block and the owned `github-read` profile, backs up any configuration it changes and preserves unrelated settings.
   2. Then run the removal command from branch 1. Plugin removal alone does not edit `$CODEX_HOME/AGENTS.md` or clear that profile.
3. **Legacy shims from pre-release development.** Run `$codex-rig:agent-shims remove` and approve the exact plan when one exists, before any plugin removal.

Removing the plugin first deliberately leaves thin shim files behind. Those shims break because role cards and verifier live in the removed plugin cache, and they are not auto-deleted.

Recovery:

1. Reinstall `codex-rig@borda-ai-rig`.
2. Start a fresh session.
3. Run `doctor`.
4. Run the approved `remove`.

Compatible historical state can authenticate guarded cleanup. Verification failure remains blocked; no force cleanup is provided. Files copied by older `sync.sh` versions are covered by the legacy copy cleanup warning under [Update or reinstall](#-update-or-reinstall).

See also: [Codex Rig — roles and routing](roles-and-routing.md) · [Codex Rig — quality gates and artifacts](quality-gates.md) · [Codex Rig — PR review to remediation](pr-review.md) · [Codex Rig — network access and command preapproval](approvals-and-network.md) · [Codex Rig — design notes and package reference](reference.md)
