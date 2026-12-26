# Codex Rig — design notes and package reference

[📖 Codex Rig README](../README.md)

What changed from the idealized design, the package layout and development and verification. I kept the design history here on purpose: it explains why the plugin ships role cards instead of installed agents.

## 🎯 What changed from the idealized design

The initial design assumed plugin could bundle named agents with model, sandbox, approval, and nesting controls. Implementation evidence changed that architecture:

1. **Agents became role cards.** The behavioral instructions remain full-fidelity, versioned product assets, but they are no longer presented as directly installable native agents.
2. **Selection became injection.** Skills load exact role card and inject it into runtime blank agent. This preserves parallel specialist reasoning when available without inventing selector that Codex does not expose.
3. **Inline execution became mandatory fallback.** When safe blank-agent route is unavailable, parent applies card serially and reports lost independence.
4. **Thin shims became cleanup-only.** `install` fails closed until runtime selection is observable and testable.
5. **Project configuration left product.** Models, MCP, and repository runtime defaults belong to user/project configuration. The plugin distributes reusable workflows, roles, hooks, helpers, evidence fixtures, and one inert global-instructions template.
6. **Install identity became immutable.** Released package bytes are tied to SemVer version and manifest hashes; README or code changes require new version rather than same-version cache drift.

If Codex later exposes custom-agent selection, named shims can be reconsidered behind fresh runtime probes without changing skill or role-card semantics.

<a id="-capability-details"></a>

## 🧩 Capability details

The README lists what Codex Rig adds in one line each. This section keeps the execution detail behind those lines.

- **Evidence-backed completion:** workflows write reports under one of two paths:

  - `.reports/codex/<skill>/<canonical-safe-identity>/run-<NNN>/` for bounded validated non-sensitive identity;
  - `.reports/codex/<skill>/<timestamp>/` otherwise.

  Raw arguments are never serialized into paths. PR reviews and PR-targeted remediation use identity `pr-<number>`. Every workflow validates digest-bound final response after gates and discloses failed gates and confidence limits.

- **Auditable commit handoffs:** every proposed or created commit records all meaningful changes, concrete impacts, executed verification, and residual limits in commit body.

- **Readable reports:**

  - Reports open with a substantive outcome judgment and end with Recommendations / next steps, listing concrete work with an owner. When the goal remains open and no action is immediately feasible, the report gives one best way forward and its prerequisite.
  - Versions and slash-separated prose remain readable.
  - Next steps use Owner, Issue and Action columns; verification uses Check, Status and Evidence columns. Verification evidence stays in the same row, with compact `Log` links for existing files; other table paths remain below their tables.
  - Previously validated reports retain their original rendering.
  - Run directories use atomic unique allocation; collected PR runs retain their readable PR identity and numbered run sequence.

- **Concurrent PR reviews:** Different PRs run concurrently in detached linked worktrees. Reviews of the same PR queue. Protected shared-state operations take an exclusive lock through integrity verification and cleanup.

- **Fork checkout during remediation:** A branch collision shows both tips, ahead/behind counts and a file diffstat before you choose how to preserve the local branch. Linked worktrees share branch names.

- **Review and recovery** — Capture Python impact at the verified PR head before editing. A delivery commit cannot replace that evidence. Use `check-draft` for handoff omissions and the previous gate attempt’s `rerun.txt` to see why checks repeated. Recovery requires a verified checkpoint and an inactive prior owner.

- **Targeted tests** — Explicit paths use filename and import matching. Whole changes can use Codemap. Git discovery includes non-ignored new tests, respects worker hooks and excludes ignored build copies.

- **Cold PR review and remediation:** `$code-review #123` and `$code-remediate #123 +review` preserve current PR evidence and local merge context.

- **No stale dismissal:** remediation reassesses review concerns against current code after conflict-resolution line changes; `stale` is not a triage or resolution status. Other evidence-backed dispositions are unchanged.

- **Calibration:** fixed and behavioral checks measure recall, precision, confidence accuracy, routing leaks, stale assumptions, fixture misuse, unjustified local imports, and incomplete abstractions.

- **Embedded review findings:** review and remediation enumerate suggestions inside collapsed bot comments individually, retain parent evidence and per-finding identities, reconcile advertised counts before grouping, and track each disposition. Shared locations alone never justify merging distinct obligations.

- **Safe legacy cleanup:** authenticated, exact-plan removal exists for thin shims created during pre-release development.

<a id="-package-layout"></a>

## 🏗️ Package layout

| At a glance |  |
| -- | -- |
| Contents | 15 workflows, the `agent-shims` lifecycle manager and 15 canonical role cards |
| Integrity | `package-manifest.json` records exact packaged file and role-card hashes |

```text
codex-rig/
├── .codex-plugin/plugin.json
├── assets/AGENTS.md        # inert global-instructions template
├── assets/images/          # parallel split, approvals, gates, evidence diagram
├── skills/                 # 15 workflows + agent-shims lifecycle manager
├── roles/                  # 15 canonical role cards
├── shared/                 # gates, helpers, orchestration, artifact contracts
├── runtime/calibration/    # fixed, behavioral, and live calibration assets
├── hooks/                  # session reply style and read-only diagnostics
├── scripts/                # package, role, and shim lifecycle executables
├── tests/                  # package and cross-platform acceptance tests
└── package-manifest.json   # exact packaged file and role-card hashes
```

> [!IMPORTANT]
>
> The installed cache is immutable input. Workflows never edit their own plugin root or manually patch Codex plugin configuration.

Per-script documentation lives in [scripts/README.md](../scripts/README.md); helper CLI conventions are in [Helper CLI Contract](../shared/helper-cli-contract.md).

## 🧪 Development and verification

| At a glance |  |
| -- | -- |
| Gate runner | The checkout's `shared/run_gates.py` |
| Platforms | Linux, macOS and Windows; `--update` is POSIX-only |

When running a gate to verify Codex Rig itself, use the checkout's `shared/run_gates.py`. This binds the runner and the tested sandbox and pytest helpers to the same source version.

From repository root:

```bash
plugins/codex-rig/bin/python plugins/codex-rig/scripts/build_package.py --update
plugins/codex-rig/bin/python plugins/codex-rig/scripts/build_package.py --check
plugins/codex-rig/bin/python plugins/codex-rig/scripts/validate_package.py
python3 -m pytest -q plugins/codex-rig
NO_MKDOCS_2_WARNING=1 python3 -m mkdocs build --strict
```

- The test suite requires pytest 9 or newer.
- On Windows, `build_package.py --check`, package validation, calibration, and tests are native. Authoritative manifest regeneration (`--update`) remains POSIX-only because released mode bits are part of package contract. Regenerate the package manifest after docstring or README edits because shipped bytes are hashed.
- The `codex-rig-changelog-version` pre-commit hook requires an exact `## <version>` heading in `CHANGELOG.md` for the current `.codex-plugin/plugin.json` version.
- The package is accepted only when all of these hold:
  - the generated manifest is current;
  - every recorded file hash matches;
  - plugin-only copied-tree tests pass;
  - lifecycle safety tests pass;
  - Windows collection and path behavior pass;
  - the offline calibration harness passes;
  - public documentation builds without warnings.
- The installed-package-safe gate (`python3 -m pytest -q plugins/codex-rig/tests/packaging/package/test_installed_package_gate.py`) copies only manifest-declared payload into a disposable cache and runs package-safe tests without checkout context.
- The repository CI matrix runs the complete plugin suite on Linux, macOS, and Windows with Python 3.11 and 3.14, plus Python 3.10 on one pinned `ubuntu-24.04` runner.
- A live local reviewer wave probe is separately authorized and manual; it never runs in CI.

See also: [Codex Rig — roles and routing](roles-and-routing.md) · [Codex Rig — quality gates and artifacts](quality-gates.md) · [Codex Rig — PR review to remediation](pr-review.md) · [Codex Rig — network access and command preapproval](approvals-and-network.md) · [Codex Rig — operations](operations.md)
