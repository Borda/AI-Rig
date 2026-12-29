# Efficiency Mode — foundry:audit

<!-- file: efficiency.md — consumers: audit/SKILL.md -->

Triggered by `/foundry:audit --efficiency`. Read+executed by `/foundry:audit` when `--efficiency` flag present.

## Mode: efficiency

**Trigger**: `/foundry:audit [<scope>...] --efficiency`

Sweeps agents and skills for cost inefficiency signals. Does NOT run standard per-file quality audit (Steps 3–6) — efficiency-only analysis. Generates prioritized cost-reduction plan with estimated savings. Static phases produce heuristic estimates only. With `--measured`, Phase B3 adds measured dollars from this project's real transcripts for every inline skill that declares `model:`, and keeps a baseline so a re-run prints the post-fix delta; every other savings figure stays directional guidance.

**Scope resolution**: same as standard audit. No scope = all agents + skills across plugins + `.claude/`. Named scope = union of resolved file sets. Fragment files (`*/modes/*`, `*/templates/*`, `*/_shared/*`): skip checks 1–3 and 6 (no model frontmatter); run checks 5 (token bloat) and 7 (bin/ extraction) only.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/audit-state-${CSID}/run-dir" 2>/dev/null || RUN_DIR=""
if [ -z "$RUN_DIR" ] || [ ! -d "$RUN_DIR" ]; then
  RUN_DIR=$(python -I "$PLUGIN_ROOT/bin/make_run_dir.py" .reports/audit)  # timeout: 5000
  [ -z "$RUN_DIR" ] && { printf "! BREAKING: make_run_dir.py returned empty path\n"; exit 1; }
  mkdir -p "${TMPDIR:-/tmp}/audit-state-${CSID}"
  python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/audit-state-${CSID}/run-dir" "$RUN_DIR" || exit $?
fi
mkdir -p "$RUN_DIR/efficiency"
echo "Run dir: $RUN_DIR"
```

This RUN_DIR replaces Step 3 setup (skipped in efficiency mode) — unless a prior mode in the same combined invocation (e.g. `--adversarial --efficiency`) already minted one; then it is reused, never clobbered.

For every Agent spawn below (Phases A, B2, C), Write `<RUN_DIR>/agent-watch-efficiency-<phase>-<wave>.tsv` at the run root in the spawn response, one `<unique-agent-name>\t<output-file-or-dash>\t900` row per agent; use `-` for multi-file batches. Follow SKILL.md Step 3 notification/deadline handling.

**Phase A — Per-file efficiency audit** (parallel foundry:curator spawns, same batching rule as Step 3 (`EFFECTIVE_BATCH`) — efficiency skips Step 3, so recompute the value here):

Spawn **foundry:curator** per file with efficiency-specific prompt:

> Audit `<file>` for cost and efficiency signals only. Do NOT run general quality checks. Check:
>
> 1. **Model tier**: `model:` declared? `opusplan` as subagent frontmatter runs `sonnet` (subagents never enter plan mode) — flag it; use `opus` or `sonnet` explicitly. If `model: opus`, does task genuinely require reasoning depth — adversarial multi-step analysis, architectural design, complex implementation? Flag if task primarily: template fill, pattern matching, structured summarization, orchestrator-only dispatch, or single-pass structured write.
>
>    **Performance-safety sub-check (mandatory before any downgrade recommendation)**: does agent produce quality-sensitive output? Signals: public-facing text (contributor replies, blog posts), security analysis (OWASP, exploit reasoning), adversarial reasoning, complex multi-file code design, creative original content. Any signal present → add `performance_risk: medium|high` to finding, require empirical validation note — do NOT recommend downgrade as P1/P2 without this caveat. A lower-cost model degrading output quality is not an efficiency gain.
>
> 2. **Effort level**: `effort: xhigh` declared? Flag if agent read-only, single-pass, or executes a fixed decision tree — xhigh planning budget has nowhere to spend. Exception: `xhigh` on a sonnet-tier agent acceptable only for these roles: security/adversarial review (qa-specialist), public-facing content writer (creator, oss:shepherd). All other sonnet roles: flag regardless of quality-sensitivity claim. Opus-tier roles (challenger, sw-engineer, solution-architect) fall outside this sonnet exception — judge their `xhigh` on task depth alone.
>
> 3. **Model declaration placement**: agents and `context: fork` skills — no `model:` → session model inherited; flag with recommended tier (opus/sonnet/haiku based on role complexity). Inline skills (no `context: fork`) — inverse: flag any `model:` declared, in every plugin in scope (cross-plugin, not only foundry; name the owning plugin in the finding). Skills docs: the override "applies for the rest of the current turn" and replaces the session model, so the cached prefix is rewritten on entry and again on the next prompt; fix = drop `model:`, keep `effort:`. Report this check as its own line for every skill (`placement: ok` or `placement: INLINE_MODEL`): the check 1 verdict that a tier "fits" the role never answers placement — a skill can fit its tier and still be misplaced (tier ladder and author checklist: `rules/model-tiering.md`). `disable-model-invocation: true` changes neither case: blocks only Claude-automatic invocation, subagent preloading, scheduled dispatch — skill still user-invocable via `/skill-name` and still runs a model.
>
> <!-- Item 4 (dead model spec) removed: `disable-model-invocation: true` blocks only Claude-automatic invocation, subagent preloading, and scheduled dispatch — user-typed `/skill-name` still runs and `model:` still governs it. Numbering gap at 4 is intentional; items 5–9 keep their numbers because E8/E9 are named identifiers referenced across this file and the envelope schema. -->
>
> 5. **Token bloat**: identify inline reference blocks >40 lines loading unconditionally but applying only to a subset of invocations (e.g. ML-specific patterns for non-ML projects, hook authoring for non-hook tasks, domain CI blocks always loaded). Flag with estimated line count + suggested gate/extraction. A block "applies only to a subset" if its heading keyword doesn't appear in the skill's `description:` field or is scoped by a conditional the skill rarely enters. Curator must verify subset-applicability before flagging — do not flag always-on decision tables or check indexes.
> 6. **Tool grant scope**: agent files — does `tools:` include `*` or tools unused in the agent's workflow prose? Skill files — does `allowed-tools:` include `*` or tools unused in the skill workflow body? `disable-model-invocation: true` is no exemption (check 3) — user-typed `/skill-name` still runs a model with these grants.
> 7. **Bin/ extraction candidates**: scan fenced code blocks of any language (bash, python, sh, perl, etc.) for self-contained patterns appearing 3+ times in this file with only constant differences (variable names, path segments, string literals). Self-contained means: block produces output to stdout, has no shell function definitions, reads no caller shell state beyond `$HOME`, `$ARGUMENTS`, `$RUN_DIR`, `$AUDIT_TPL`. Flag each candidate: block language, purpose, occurrence count, suggested `bin/<script-name>.py` (bin/ is Python-only — `.sh` does not run on native Windows). Also flag a spawn prompt that itself lists five or more literal `gh`/`git` commands: that fetch belongs in a `bin/` script whose output file the agent reads (`rules/model-tiering.md` §Delegate lean). Skip: blocks defining bash functions, blocks mutating shell state used in later blocks. 7b. **Prose compression candidates**: scan inline fenced code blocks and bin/ call-site descriptions. Flag when: (a) inline block — `tokens(block) > tokens(equivalent prose/table/schema)` at identical precision; (b) bin/ call-site — `tokens(call-site description) >= tokens(prose equivalent)`. Exempt: examples, templates, blocks carrying exact executable syntax. Severity: low. Fix: replace with prose/table/schema (Case 1) or delete script and replace call-site with prose (Case 2). Ref: `bin-authoring-guide.md §Prose over Code (Token Compression)`.
>
> <!-- GUARD-RAILS: never flag as E8/E9 — these look verbose but are load-bearing -->
>
> <!-- (a) Structural protocols: convergence limits, iteration caps, loop bounds, agent deadline constants (`agent-watch-<batch>.tsv` deadline seconds), security gates (adversarial pre-apply validation, AskUserQuestion before destructive ops), NON_AUTO_FIXABLE bypass lists, confidence block requirements, task hygiene protocols, JSON envelope contracts, file-based handoff requirements, batch-size guards, Fix Action Hierarchy multi-step rules, post-fix verification protocols, reversibility checks, <antipatterns-to-flag> curator rules. -->
>
> <!-- (b) High-stakes path reinforcement: 3+ restatements on irreversible operations, destructive edits, security boundaries are expected and exempt — any section whose heading or surrounding context names git push, settings.json mutation, external messages, force operations, or dropping data. -->
>
> <!-- (c) Domain-specific constraints: any instruction not inferable from agent/skill role alone — escalation protocols, output format specs (field names, file naming), cross-plugin coordination rules, permission model constraints. -->
>
> 08. **Instruction complexity (E8)**: instructions disproportionately complex relative to operation governed? Flag when:
>
>     - (a) same behavioral constraint restated 3+ times with different wording in same logical section — exempt: high-stakes path reinforcement (guard-rail (b) above)
>     - (b) conditional logic nested >3 levels with no meaningful behavioral difference between branches
>     - (c) >100-word preamble preceding single atomic action with no new constraints added
>     - (d) step with ≥5 sub-bullets where ≥3 restate same rule — exempt: Fix Action Hierarchy and structural-protocol lists (guard-rail (a) above)
>
>     Never flag guard-rail taxonomy items above. Severity: medium. Fix: consolidate redundant restatements to one canonical statement; flatten trivially equivalent branches. For each E8 finding in the report file include columns: `check` (E8), `location` (line range), `issue` (one-line), `impact` (estimated lines reduced), `suggested simplification`.
>
> 09. **Behavioral noise (E9)**: do instructions describe behavior any capable frontier model performs by default, or contradict each other? Flag when:
>
>     - (a) instruction verbatim duplicates documented default Claude Code behavior already enforced by `CLAUDE.md` or `settings.json` — verifiable by grep, not opinion
>     - (b) abstract directive with no observable behavioral constraint ("be thorough", "ensure quality") — identical behavior present or absent
>     - (c) two instructions in same file that cannot both be satisfied — contradiction is noise
>     - (d) "IMPORTANT: do X" where X explicitly stated in an adjacent Bash block or step header in same file — same-file structural evidence required
>
>     Omit (a) and (d) when no file-internal or CLAUDE.md/settings.json evidence exists — do not flag on inference. Never flag guard-rail taxonomy items above, domain-specific constraints, or format contracts. Severity: low. Fix: remove or replace with concrete behavioral constraint. For each E9 finding in the report file include columns: `check` (E9), `location` (line range), `issue` (one-line), `impact` (estimated lines reduced), `suggested simplification`.
>
>     Write findings to `<RUN_DIR>/efficiency/efficiency-<file-slug>.md` where `<file-slug>` = `<plugin>-<skill-dir-name>` for skills (e.g. `foundry-audit`, `oss-review`) or `<plugin>-<agent-name>` for agents (e.g. `foundry-curator`). `.claude/` files prefix with `local` (e.g. `local-audit`). Never use bare `efficiency-SKILL.md` — all skills share that basename.
>
> 10. **Ceremony turns (E10)**: each fenced bash block is one billed turn, and a turn re-reads the whole live context — measured mean 221,527 tok, 69.2% of spend, so a block that does only bookkeeping costs the same as one that does real work. Flag:
>
>     - (a) two or more setup-only blocks before the file's first substantive step — a block is setup-only when its content is limited to `export CSID`, flag parsing, run-dir creation, `mkdir`, sentinel writes and echo-backs; name the merge target
>     - (b) a block whose sole purpose is loading a shared doc shorter than ~15 lines — inline the text and delete the call
>     - (c) a `write_skill_contract.py` block adjacent to another block with no decision point between them
>     - (d) a step instructing `TaskCreate`/`TaskUpdate` as the only action of a response, against `CLAUDE.md` §Task Management ▸ In-session task tracking
>
>     Report `export CSID` occurrences as the block-count proxy. **Never flag a split that carries a model decision** — a value the model picks between the blocks, an `AskUserQuestion`, a pause or offer-to-build gate, or a branch on an earlier block's output: merging past one of those runs the second block with the wrong state, which is a correctness bug, not a saving. State the decision point in the finding when declining to flag. Severity: medium for (a) and (c), low for (b) and (d). Fix: one merged block per setup phase, commands and sentinels preserved verbatim. For each E10 finding include columns: `check` (E10), `location` (line range), `issue` (one-line), `impact` (turns removed), `suggested merge`.
>
> Return ONLY: `{"status":"done","file":"<path>","issues":N,"severity":{"critical":N,"high":N,"medium":N,"low":N},"top_issue":"<one-line>","cheapest_viable_model":"<model or unchanged>","e8_complexity":N,"e9_noise":N,"e10_ceremony":N,"confidence":0.N,"summary":"<one-line>"}`

**Phase B — System-wide spawn pattern + duplication scan** (parallel with Phase A):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r LOCAL_MODE < "${TMPDIR:-/tmp}/audit-state-${CSID}/local-mode" 2>/dev/null || LOCAL_MODE="false"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/audit-state-${CSID}/run-dir" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — audit run-dir sentinel missing; Phase B cannot place its scan"; exit 1; }
SCAN_OUT="$RUN_DIR/efficiency-scan.txt"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$SCAN_OUT" || exit $?
set -o pipefail  # tee would otherwise hide a scanner crash behind its own exit 0
if [ "$LOCAL_MODE" = "true" ]; then
  python -I "$PLUGIN_ROOT/bin/scan_efficiency_signals.py" --scan-dir "plugins/" | tee -a "$SCAN_OUT" || echo "⚠ Phase B scan failed — say so in the report"  # timeout: 60000
else
  # installed context: project .claude/ plus every installed plugin's current root — the plugins live there, not under .claude/
  if [ -d ".claude/" ]; then python -I "$PLUGIN_ROOT/bin/scan_efficiency_signals.py" --scan-dir ".claude/" | tee -a "$SCAN_OUT" || echo "⚠ Phase B scan failed — say so in the report"; fi  # timeout: 60000
  _N=0
  while IFS= read -r p; do
    m="${p%/*}"; m="${m##*/}"
    r=$(python -I "$PLUGIN_ROOT/bin/resolve_plugin_root.py" --plugin-name "${p##*/}" --marketplace "$m" 2>/dev/null) || continue
    [ -n "$r" ] || continue
    _N=$((_N + 1)); python -I "$PLUGIN_ROOT/bin/scan_efficiency_signals.py" --scan-dir "$r" | tee -a "$SCAN_OUT" || echo "⚠ Phase B scan failed — say so in the report"  # timeout: 60000
  done < <(find "$HOME/.claude/plugins/cache" -mindepth 2 -maxdepth 2 -type d 2>/dev/null)
  [ "$_N" -gt 0 ] || echo "⚠ Phase B: no installed plugin root resolved — plugin agents/skills NOT scanned; say so in the report"
fi
```

**Phase B2 — Code block purpose-grouping + extraction feasibility (Check 33, parallel with Phase A+B)**:

Scope: per plugin — compare blocks within same plugin only (cross-plugin overlap also captured here). `--efficiency` active → **skip Check 17** — Phase B2 subsumes it: DUPLICATE clusters (max-sim ≥ 0.90) are the Check 17 findings at higher resolution.

**Primary signal: functional purpose, not syntactic similarity.** Syntactic line-intersection is blind to conditional-inversion and variable renaming — two blocks implementing same logic written differently have low syntactic overlap but identical purpose. Group by purpose first; syntactic overlap only as secondary confirmation and DUPLICATE label.

<!-- policy-sibling: plugins/cc_foundry/skills/audit/templates/checks-skills-duplication.md (Check 33b Phase 2 — same Gate/Score spec) -->

Spawn **foundry:curator** per plugin with this prompt:

> Enumerate every fenced code block (```` ```bash ````, ```` ```python ````, ```` ```sh ````, etc.) in all `.md` files under `plugins/<name>/` — including `modes/`, `templates/`, `_shared/` subdirs. Assign each a block ID: `<plugin-abbrev>-<skill-slug>-B<n>` (e.g. `fnd-audit-B3`, `fnd-audit-modes-efficiency-B2`). Record: ID, source file, start line, language, line count, total lines across cluster.
>
> **Step 1 — Purpose statements**: for each block, write a one-sentence purpose statement describing what the block does functionally (not how) — e.g. "resolves `_shared/` path from plugin cache", "detects codex plugin availability", "sets LOCAL_MODE-aware glob vars", "emits boilerplate-duplication counts". Same wording of different goal = different cluster. Different wording of same goal = same cluster.
>
> **Step 2 — Purpose clusters**: group blocks with equivalent purpose into clusters. Primary grouping. Singletons omitted. Assign cluster ID `C<n>`.
>
> **Step 2a — Computational equivalence gate (mandatory before finalizing any cluster)**: purpose-statement wording similarity necessary but not sufficient — two blocks that *sound* alike can compute different things. Before finalizing a cluster (and before proposing any "site B bypasses/duplicates site A" relationship), verify:
>
> - (a) same output destination *namespace* — `.reports/audit/*` and `.reports/research/*` are different namespaces even when both blocks "write a report file"
> - (b) same input parameters/env vars consumed
> - (c) same side-effect semantics (write vs read vs delete)
>
> Members target structurally different destinations or inputs despite similar wording → split into separate clusters, do not merge. Any auto-fix proposal renaming/redirecting one site's output to match another's requires this equivalence evidence stated in cluster row; omit auto-fix suggestion (report cluster only) when evidence inconclusive.
>
> **Step 3 — Syntactic similarity (secondary)**: for each cluster, normalize each member block: strip `#` comment lines → collapse whitespace → replace path segments / slugs / numeric literals with `<STR>` → **replace ALL concrete argument/parameter values** (flag values after `--flag`, option strings, RHS of variable assignments `FOO="val"`) with `<ARG>`; keep structural tokens. Compute `sim(A,B) = 2 × |lines(A_norm) ∩ lines(B_norm)| / (|A| + |B|)`. Record max-sim within cluster. Mark cluster **DUPLICATE** if max-sim ≥ 0.90 (blocks are near-identical, not just same-purpose).
>
> **Table 1 — Purpose clusters**:
>
> ```
> | Cluster | Block IDs | Files | Lang | Lines each | Total lines | Est. tokens/call | Purpose | Max-sim | Duplicate? |
> ```
>
> (Total lines = sum of Lines each across all instances; Est. tokens/call = (lines_per_instance − 1) × ~4 — tokens saved per calling-skill invocation when block extracted to bin/)
>
> **Table 2 — Extraction scoring**: for each cluster, apply gate then score:
>
> - **ParamSlots**: count of distinct `<ARG>` placeholder slots after normalization = how many CLI parameters the extracted script would need.
> - **Tokens**: estimated token count of one block instance.
> - **Never-extract list — checked first, before the gate.** A cluster matching any of these isn't a candidate at all; record in Table 1 with reason, omit from Table 2:
>   - Replacement costs more than the block. A one-command block (`git diff HEAD~3..HEAD --stat`) becomes a longer invocation line — extraction is a net token loss.
>   - Block marked `# audit-skip` on its first line, or prose beside it declares the duplication intentional.
>   - Block's only purpose is echoing values for the model to read, no computation behind them.
>   - One-off glue under ~10 lines, single file only.
>   - Body carries model-substituted placeholders (`<changed_files>`, `<TARGET>`) rather than shell variables — a template, not executable code.
>   - Block is an `Agent(...)` prompt, an output template, or a prompt string assigned to a shell variable.
>   - Block is a propagated copy owned by another plugin's MANIFEST entry — extract at the canonical, never at a copy.
>   - Shape load-bearing for a permission hook: `IFS= read -r VAR < "${TMPDIR:-/tmp}/…-${CSID}"` sentinel reads pass `sentinel-read-allow.js` by shape, and a `$(python …)` replacement reintroduces the prompt they exist to avoid.
> - **Gate** = `G1:P/F · G2:P/F · G3:P/F` — all must pass or Verdict = HOLD:
>   - G1 (Size OR execution cost): block > 100 tokens (payload cost), **OR** block launches an external interpreter process (subprocess/heredoc/`-c` invocation of python/node/perl/ruby/etc) **and** occurs ≥3× in cluster (execution cost — N forked interpreters is real overhead even when each instance is token-small; a tiny `python -c "..."` one-liner repeated 84× must not gate out on size alone)
>   - G2 (Independence): no branch on prior LLM decision that cannot become explicit arg
>   - G3 (Identity): has computational meaning outside orchestration prose (high env-var coupling = G3 fail)
> - **Score** = sum of applicable positive-dimension weights when gate passes:
>   - Testable (deterministic I/O, writable pytest/shellcheck test) +2
>   - Reuse (same logic in 2+ .md files) +2
>   - Token drain (block > 300 tokens) +2
>   - Process overhead (external interpreter launched ≥3× in cluster — extraction collapses N process forks into 1 script invocation) +2
>   - Lintable (shellcheck/ruff directly applicable) +1
>   - Run frequency (executes >1× per skill invocation) +1
>   - Standalone debuggable (runnable with no SKILL.md context) +1
> - **Verdict**: HOLD (any gate fail) · LOW (0–1) · MEDIUM (2–3) · HIGH (≥4)
>
> ```
> | Cluster | ParamSlots | Tokens | Gate | Score | Verdict | Differs-by | Recommended extraction |
> ```
>
> **Differs-by**: list the concrete `<ARG>` slot values that vary across cluster instances — these become named CLI parameters in the extracted script signature. Recommendation = concrete: e.g. `Extract → bin/find_plugin.py --plugin <name>; N call sites become python "${CLAUDE_PLUGIN_ROOT}/bin/find_plugin.py" --plugin codex`.
>
> **Severity**: DUPLICATE cluster (max-sim ≥ 0.90) → **high** regardless of gate/score; HIGH verdict → **medium**; MEDIUM verdict → **low**; LOW or HOLD → Table 2 only (not a finding). Python blocks with HIGH verdict → medium; note approval-prompt impact only for capture forms (`VAR=$(python …)`), never bare `python` (allow-listed).
>
> Write to `<RUN_DIR>/efficiency/efficiency-check33-<plugin>.md`. Return ONLY: `{"status":"done","file":"<path>","clusters":N,"findings":N,"severity":{"high":N,"medium":N,"low":N},"confidence":0.N,"summary":"<one-line>"}`

**Phase B3 — Measured evidence for inline `model:` pins**: only with `--measured`. The steps live in `efficiency-measured.md`, loaded here so a plain `--efficiency` run does not carry them; run after the Phase B scan block.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r LOCAL_MODE < "${TMPDIR:-/tmp}/audit-state-${CSID}/local-mode" 2>/dev/null || LOCAL_MODE="false"
IFS= read -r MEASURED < "${TMPDIR:-/tmp}/audit-state-${CSID}/measured" 2>/dev/null || MEASURED="false"
[ "$MEASURED" = "true" ] || { echo "Phase B3 skipped — no --measured"; exit 0; }
python -I "$PLUGIN_ROOT/bin/load_mode.py" audit modes efficiency-measured.md $( [ "$LOCAL_MODE" = true ] && echo "--local" )  # timeout: 5000
```

Execute the steps loaded above.

**Phase B4 — Size to importance (E11)**: deterministic, zero model tokens, the source tree only; it also covers `rules/`, which the per-file sweep above does not. Each block of instruction text is judged spine or complement (complement only on proof: an opt-in flag gate or rationale vocabulary; doubt means spine; a flag-only step counts only what its flag scopes, a flag-only heading its section up to a default-path sub-heading). Only complement is flagged: `move` out of always-loaded or flag-only text, `trim` when lazy text weighs over twice the median per obligation. Spine is not flagged for size, by keyword proof and not by guarantee; a spine block that is too thin is not detected here.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r LOCAL_MODE < "${TMPDIR:-/tmp}/audit-state-${CSID}/local-mode" 2>/dev/null || LOCAL_MODE="false"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/audit-state-${CSID}/run-dir" 2>/dev/null || RUN_DIR=""
[ "$LOCAL_MODE" = "true" ] || { echo "Phase B4 skipped — needs --local (the plugin source tree)"; exit 0; }
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — audit run-dir sentinel missing; Phase B4 cannot place its report"; exit 1; }
set -o pipefail  # the writer would otherwise hide a scorer crash behind its own exit 0
# writer replaces a planted link at the name, never writes through it; report appears once the scorer ends
python -I "$PLUGIN_ROOT/bin/size_importance.py" --json "$RUN_DIR/size-importance.json" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$RUN_DIR/size-importance.md" -; B4_EXIT=$?  # timeout: 60000
if [ "$B4_EXIT" -ne 0 ]; then
    printf '%s\n' "⚠ Phase B4 failed — say so in the report" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --append "$RUN_DIR/size-importance.md" - || exit $?
fi
cat "$RUN_DIR/size-importance.md"
```

**Phase C — Aggregate, score, and plan** (after A+B+B2+B3+B4 complete):

Spawn **foundry:curator** consolidator to merge all findings:

> Read all per-file reports from `<RUN_DIR>/efficiency/efficiency-*.md` and all Check 33 reports from `<RUN_DIR>/efficiency/efficiency-check33-*.md`. Also read Phase B and Phase B4 bash output passed as context. Deduplicate findings by `(file, finding_type)` pair — Phase A curator and Phase B bash both scan for the missing-model condition; prefer Phase A curator finding (has file context) over Phase B bash line (no context) when both report same file+condition. **Phase A silence never removes a Phase B line**: every `INLINE_MODEL` and `NO_MODEL` line is a model-placement finding on its own, even when the Phase A report calls the tier a fit — only a Phase A finding for the same file and condition replaces it. Also read `<RUN_DIR>/measured-efficiency.md` when present (only a `--measured` run writes it): attach each skill's R1 dollars per occurrence, pre-gate median and baseline delta to its model-placement row, and rank those rows by measured dollars × run count above wording findings.
>
> Produce a cost-reduction report with these sections:
>
> 01. **Cheapest Viable Model table** — one row per agent/skill with cost issue: `| file | current model+effort | minimum viable | rationale | estimated saving |`; saving = opus→sonnet: LARGE, xhigh→high: MEDIUM, xhigh→medium: MEDIUM (heuristic tiers — not measured against live run costs)
> 02. **Unbounded Spawn Patterns** — list files with uncapped per-item agent dispatch; recommended cap + batch strategy
> 03. **Token Bloat Hotspots** — top 5 files by redundant inline content; section name, line count, suggested action
> 04. **Boilerplate Duplication + Bin/ Extraction Candidates** — pattern name × occurrence count × total redundant lines × extraction target; for each bin/ candidate from Phase A+B: block purpose, occurrence count, suggested `bin/<script-name>.py`, estimated line reduction. Merge with Check 33 (Phase B2) similarity clusters: include Table 1 and Table 2 per plugin inline in this section, sorted by feasibility HIGH→LOW
> 05. **Model Declaration Placement** — agents and `context: fork` skills inheriting session model (recommended tier per file); inline skills declaring `model:` in any plugin, owning plugin named per row (drop it, keep `effort:`), each with its measured R1 dollars per run when Phase B3 found sessions (for a skill whose pin is already removed, report the delta as provisional: sessions from before the fix still sit in the window) — the dollar figure goes into the per-category question so the user decides with it in front of them. A model-tier finding no user decision has closed stays in the next run's report; the scanner re-emits it every run, so it cannot drop silently
> 06. **Prioritized Improvement Plan** — P1 (critical: correctness/highest cost), P2 (high: model downgrades), P3 (medium: hygiene/dedup), P4 (low: compression); each item: file + exact change + estimated saving + `performance_risk: low|medium|high`. Items with `performance_risk: high` auto-downgrade to P-HOLD (do not apply without empirical benchmarking). Items with `performance_risk: medium` stay in plan, carry a `⚠ validate first` marker.
> 07. **Estimated Combined Savings** — rough directional reduction for most common workflows if all P1+P2 applied; savings are heuristic estimates, except the model-placement rows that carry measured Phase B3 dollars (shown as measured); directional guidance, not engineering targets
> 08. **Instruction Quality Issues** — table of E8/E9 findings aggregated from per-file envelopes (`e8_complexity` + `e9_noise` fields) and detailed findings in `efficiency-*.md` reports: `| file | check | location | issue | impact | suggested simplification |`; sorted by estimated noise reduction (high→low). NON_AUTO_FIXABLE — E8 findings contribute to `medium` count; E9 findings contribute to `low` count; both enter option (c) "Fix ALL" as an `instruction-quality` question folded into the model-tier category's `AskUserQuestion` call (its own call only when no model-tier finding exists) — never a fifth call past `fix.md`'s 4-call cap. Do not auto-fix instruction-quality findings via options (a) or (b). Omit section entirely when both E8 and E9 totals are zero.
> 09. **Ceremony Turns** — table of E10 findings from per-file envelopes (`e10_ceremony`): `| file | check | location | issue | turns removed | suggested merge |`, sorted by turns removed (high→low), plus an `export CSID` occurrence column per file as the block-count proxy. This section ranks by **turns**, not tokens: token-bloat findings (checks 5, 7b, E8) shrink what each turn re-reads, E10 removes turns outright, and the two are additive. Findings that merge only setup blocks are auto-fixable; any finding whose merge would cross a model decision point is reported and never auto-fixed. Omit section when the E10 total is zero.
> 10. **Size to Importance (E11)** — `<RUN_DIR>/size-importance.md` (Phase B4) as printed: flagged `move`/`trim` rows with tokens, load class and copy count. Report-only: no `summary.jsonl` row and no fix-gate category. Only text the scorer proved complement is proposed for a cut, and any move or trim goes through the Instruction-File Compression Gate (`markdown.md`). Omit section only when the file is absent (Phase B4 printed `skipped`) or the scorer reported no flagged block; when the file or the Phase B4 output shows `⚠ Phase B4 failed` or `! BLOCKED`, say so in this section. Write full report to `<RUN_DIR>/efficiency/efficiency-report.md`. End report with `## Confidence` block per quality-gates.md format (Score, Gaps, Refinements).
>
> Stage the selected rows in `<RUN_DIR>/summary.jsonl.efficiency.rec` in every mode. Standalone `--efficiency`: append the stage with `python -I "${CLAUDE_PLUGIN_ROOT}/bin/append_ledger.py" "<RUN_DIR>/summary.jsonl" --run-root "<RUN_DIR>"`, then write the audit gate inputs. With `--adversarial`, leave the stage for adversarial Phase C, the sole canonical writer, and return there before any gate. The canonical inputs are `<RUN_DIR>/aggregate.md` (non-empty, findings grouped by severity) and `<RUN_DIR>/summary.jsonl` — one compact JSON object per line, one row per P1–P4 plan item (P-HOLD excluded) plus one row per finding outside the plan (e.g. section 8 E8/E9 rows, section 9 E10 rows): `{"id":"P1-1","sev":"critical|high|medium|low","file":"<repo-relative path>","category":"<model-tier|token-bloat|bin-extraction|duplication|instruction-quality|ceremony|…>","auto_fixable":true,"one_line":"<finding description>"}`. `sev` and a non-empty `one_line` are mandatory on every row — the audit follow-up gate and `Stop` hook block without `aggregate.md` and `summary.jsonl`, and reject a row missing either field. `auto_fixable` is also false for model-tier findings and every systemic/advisory exclusion from `fix.md`; it is `false` for E8/E9 rows (NON_AUTO_FIXABLE, section 8) and for any E10 merge crossing a model decision point (section 9). Zero findings: `aggregate.md` carries a one-line no-findings note, stage an empty `summary.jsonl.efficiency.rec` and append it through the same helper to create empty `summary.jsonl`.
>
> Return ONLY: `{"status":"done","file":"<RUN_DIR>/efficiency/efficiency-report.md","critical":N,"high":N,"medium":N,"low":N,"total_issues":N,"clusters":N,"extract_count":N,"recommended_count":N,"e8_complexity":N,"e9_noise":N,"e10_ceremony":N,"top_saving":"<description>","findings":N,"summary_file":"<RUN_DIR>/summary.jsonl","confidence":0.N,"summary":"<one-line>"}` — `findings` = selected staged row count; combined-mode canonical counts are computed only after adversarial Phase C merges the stage.

**Report format** (terminal summary):

```
verdict: EFFICIENCY_ISSUES · critical: N · high: N · medium: N · low: N
code-blocks: clusters: N · HIGH: N · MEDIUM: N
instruction-quality: complexity: N · noise: N
ceremony: turns removable: N · files: N
confidence: 0.N
→ <RUN_DIR>/efficiency/efficiency-report.md

Critical: [list each]
Estimated savings (P1+P2): ~X%
```

Omit `code-blocks:` line when no clusters found (all HOLD verdicts or no Check 33 data available). Omit `instruction-quality:` line when both complexity and noise zero. Omit `ceremony:` line when the E10 total is zero.

**Step 7 Audit Report**: efficiency skips Steps 3–6, so the Step 7 Audit Report is built from `<RUN_DIR>/summary.jsonl` — `Total: N` is its row count and the report lists every row's `one_line`. The follow-up gate and `Stop` hook block until both appear.

Efficiency findings feed into standard fix pipeline (Steps 7–10). **Model-tier findings stay NON_AUTO_FIXABLE** (`fix.md`, Check 19): report only under options (a)/(b), applied only on explicit per-category user selection under (c) — invoking `--efficiency` is not that selection. A tier downgrade additionally needs `/foundry:calibrate <agent> --full --ab-test` evidence before it lands (`agents/curator.md` model policy).

**Extraction routing**: when Phase C envelope `extract_count > 0` (HIGH or MEDIUM verdict clusters), Step 11 final report prints `/foundry:distill executables (N HIGH, M MEDIUM candidates)` as plain text — no follow-up gate option (`/foundry:distill` is `disable-model-invocation`); user runs it; do NOT auto-run.

**Post-extraction orphan check**: after `/foundry:distill executables` completes, run `python -I "${CLAUDE_PLUGIN_ROOT}/bin/check_orphaned_bin.py"` — must exit 0. New orphan introduced (bin/ script created without consumer rewire) = HIGH finding; abort extraction phase, require wire-in before commit.

**Flag aliases**: `--efficiency` only (no alias).
