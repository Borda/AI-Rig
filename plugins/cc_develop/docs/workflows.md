# Develop — workflows

[← Develop README](../README.md)

Pick the sequence that matches your task: new feature, bug fix, safe refactor, review before a PR, fork workflow, high-stakes work or isolated runs. Treat each one as a starting point, then trim or reorder it for your project.

______________________________________________________________________

<a id="-workflow-overview"></a>

## 🗺️ Workflow overview

Skills chain naturally, so a typical session looks like this:

| Task | Sequence |
| -- | -- |
| New feature | `/develop:plan` → `/develop:feature` → `/develop:review` |
| Bug fix | `/develop:fix`, or `/develop:debug` first for a mysterious failure |
| Safe refactor | `/develop:plan` → `/develop:refactor` |
| Review before a PR | `/develop:review` |
| Upstream issue from a fork | `--repo <owner/repo>` on `fix`, `feature` or `debug` |
| High-stakes work | `--team` |
| Isolated run | `--worktree` |

### New feature

```text
# 1. Scope — understand what you're building before building it
/develop:plan "add rate limiting to the API gateway"

# 2. Implement — TDD contract pins the API, then implementation follows tests
/develop:feature "add rate limiting to the API gateway" --plan .plans/active/plan-add-rate-limiting-api-gateway-<ts>.md

# 3. Review before committing (optional — quality stack already ran, but useful for a final check)
/develop:review src/gateway/
```

### Bug fix

```text
# Option A: symptom is clear enough — go straight to fix
/develop:fix "RateLimiter raises AttributeError when Redis connection fails"

# Option B: mysterious failure — investigate first
/develop:debug "API gateway returns 200 on every request under high load"
# Debug writes: .plans/active/debug_api-gateway-200-high-load.md
/develop:fix "API gateway returns 200 on every request under high load" --diagnosis .plans/active/debug_api-gateway-200-high-load.md
```

### Safe refactor

```text
/develop:plan "extract request parsing into a dedicated middleware layer"
/develop:refactor src/gateway/ "extract request parsing into a dedicated middleware layer" --plan .plans/active/plan-extract-request-parsing-middleware-<ts>.md
```

### Review before a PR

```text
/develop:review    # reviews all branch commits plus uncommitted changes
```

### Fork workflow (upstream issue)

Forked repo, want to fix/implement issue reported on original upstream.

Pass `--repo <owner/repo>` to route issue fetch to upstream instead of fork:

```text
# Debug an upstream issue in your fork
/develop:debug 88 --repo owner/my-project

# Fix it — skip debug if root cause is clear
/develop:fix 88 --repo owner/my-project

# Implement a feature request from upstream
/develop:feature 123 --repo owner/my-project
```

- `--repo` accepted by `fix`, `feature`, `debug`.
- Affects only `gh issue view` call fetching issue body + comments — rest of workflow operates on local fork as normal.

### Complex or high-stakes work

Add `--team` to any code-changing skill. Spawns parallel specialist agents exploring implementation space independently.

> [!WARNING]
>
> Significantly higher token cost — reserve for multi-module changes, public API additions, auth/payment/data scope.

- In `feature` and `refactor`, the team path still runs the Step 5 quality stack and the final gate before the Final Report, and never reports the suite green earlier.
- Every team mode (`feature`, `fix`, `refactor`, `debug`) needs `~/.claude/TEAM_PROTOCOL.md`, which `/foundry:setup` (requires `foundry` plugin) writes.
- Without it the run stops with `! BLOCKED` before creating a run directory or spawning anyone.
  - Fix: run `/foundry:setup`, or re-run without `--team` for the solo path.

```text
/develop:feature "add streaming response support" --team
/develop:fix "memory leak in batch inference" --team
```

### Isolated runs — `--worktree`

| At a glance |  |
| -- | -- |
| Location | Fresh git worktree under `.claude/worktrees/` (also linked as `.worktrees/<name>`) |
| Branch | New branch **based off your current `HEAD`**, not `origin/<default>` |
| Available on | `feature`, `fix`, `refactor`; opt-in on `debug` and `review`; not on `plan` |

Add `--worktree` to run the **entire** skill inside a fresh git worktree under `.claude/worktrees/` (also linked as `.worktrees/<name>`) on a new branch **based off your current `HEAD`** (via `git worktree add HEAD` + the harness `EnterWorktree`/`ExitWorktree` tools — not `origin/<default>`).

- The branch is named after the goal; a repeated run for the same goal gets a numbered name instead of failing.
- The main working tree is never touched; on completion the skill leaves the worktree + branch on disk and reports the path/branch — **you** review and merge (never auto-merged).
- Uncommitted working-tree changes do not transfer into a worktree — commit or stash first if the run must see them.
- A default `review --worktree` refuses a dirty tree before entry so it cannot silently omit the changes being reviewed; an explicit path selects committed files.
- Available on `feature`, `fix`, `refactor` (all work stays in the worktree).
- Opt-in on the read-only `debug` + `review` (isolation guards sources, but the diagnosis/report deliverable is written to the **main tree** so downstream skills + your review can reach it).
- Not on `plan` (analysis-only, never edits).

```text
/develop:fix "off-by-one in token expiry" --worktree
/develop:refactor src/loader.py "extract batching" --worktree --team
```

- **Codemap alignment** — the index path is anchored to the git top-level (`<root>/.cache/codemap/<project>.json`), not to the session CWD.
  - A linked worktree is its own top-level, so the index still resolves per-worktree (`<worktree>/.cache/codemap/…`) — and resolves identically from any subdirectory inside it.
  - Each run owns its own ephemeral index, so any number of parallel `--worktree` runs never share or race one index; `.cache/` is gitignored so a worktree index never merges back.
  - After you merge the branch, the main index is flagged stale on the next prompt and refreshes once.
- **Composes with `--team`** — the orchestrator worktree is the integration point.
  - `--team` teammates run inside it without their own worktrees, so their edits and handoff files land there directly with no merge step.
- **Merge handoff** — keep the isolated branch and worktree.
  - To integrate it, use a separate checkout with a clean index and working tree, review the recorded branch, then merge there.
  - The skill never performs this integration automatically.

**Worktree cleanup**:

- A `--worktree` run never checks or asks about other worktrees up front.
- Only when creating its own worktree still fails after one retry does it report leaked worktrees it could reclaim and ask whether to apply cleanup.
  - Approved IDs retire eligible `agent-*`, `oss-*` and `dev-*` checkouts in place by locking them and detaching HEAD.
  - Eligible empty unregistered folders are removed.
  - A retired checkout still occupies its path. To reclaim disk, review its files, run `git worktree unlock <path>`, then `git worktree remove <path>`.
- Separately, with `foundry` installed, starting or resuming a session names `agent-*`/`oss-*`/`dev-*` trees left idle for two hours or more; no session hook removes a worktree.
- Develop and OSS create their checkouts under `.claude/worktrees/`, so Claude Code enters them without a permission prompt, and link each one as `.worktrees/<name>` where other coding agents look.
  - A link whose tree is gone is removed on the next run.
  - `.worktrees/` is shared with you and other tools: cleanup there never follows links, requires the ownership marker for real checkouts and keeps unmarked ones.
- Trees holding uncommitted work are listed and kept at any age, including `dev-*` trees you still work in.

See also: [Develop — how it works](how-it-works.md) · [Develop — plan, feature, fix, refactor](plan-and-build.md) · [Develop — debug, review, setup](debug-review-setup.md) · [Develop — configuration](configuration.md) · [Develop — troubleshooting](troubleshooting.md) · [Develop — reference](reference.md)
