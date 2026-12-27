#!/usr/bin/env python3
"""propagate_shared.py — keep byte-identical cross-plugin shared files in sync.

Some files must be identical across plugins because each plugin ships its own
copy of a shared mechanism (a plugin cannot depend on another being installed —
see plugins/CLAUDE.md "Fallback / Resilience Infrastructure"). The canonical
copy lives in one plugin; the others must track it byte-for-byte. Without
enforcement these copies drift silently (verified: the `agent-router.js`
fallback hook had three stale 168-line copies against foundry's 400-line
canonical).

This tool has a single source of truth — MANIFEST — mapping each canonical file
to the copies that must equal it.

Check mode is the default and takes no flag — there is no ``--check`` option, and
passing one exits 2 (``unrecognized arguments: --check``). ``--apply`` is the only
mode flag.

- no mode flag (default): report every copy that differs from its canonical;
  exit 1 if any differ. This is the form pre-commit / CI run.
- ``--apply``: overwrite each copy with its canonical.

Only files that are MEANT to be byte-identical belong in MANIFEST. Files that
legitimately vary per plugin (e.g. `agent-resolution.md` fallback tables,
per-plugin `rules/quality-gates.md`) must NOT be listed here.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

#: Each entry: the canonical file, and the copies that must equal it byte-for-byte.
MANIFEST: list[dict[str, object]] = [
    # One default-branch discovery contract, implemented three times; every copy runs the same cases.
    {
        "canonical": "plugins/codex-rig/tests/review/prepare/default_branch_cases.jsonl",
        "copies": [
            "plugins/cc_develop/tests/review/default_branch_cases.jsonl",
            "plugins/opencode-rig/tests/unit/evidence/default_branch_cases.jsonl",
        ],
    },
    # One gh read/write classification record, checked on the Codex argv reader, the Claude shell-text hooks and the
    # opencode-rig shell guard.
    {
        "canonical": "plugins/codex-rig/tests/github/gh_read_write_cases.jsonl",
        "copies": [
            "plugins/cc_foundry/tests/hooks/allow/gh_read_write_cases.jsonl",
            "plugins/opencode-rig/tests/unit/guardrails/gh_read_write_cases.jsonl",
        ],
    },
    {
        "canonical": "plugins/codex-rig/shared/user_questions_mcp.py",
        "copies": [
            "plugins/codemap-py/shared/user_questions_mcp.py",
            "plugins/bridge_cc-codex/bin/user_questions_mcp.py",
        ],
    },
    {
        "canonical": "plugins/codex-rig/shared/codex-user-questions.md",
        "copies": [
            "plugins/codemap-py/shared/codex-user-questions.md",
            "plugins/bridge_cc-codex/rules/codex-user-questions.md",
        ],
    },
    {
        "canonical": "plugins/codex-rig/shared/codex-user-questions-details.md",
        "copies": [
            "plugins/codemap-py/shared/codex-user-questions-details.md",
            "plugins/bridge_cc-codex/rules/codex-user-questions-details.md",
        ],
    },
    {
        # Every skill that writes a compaction boundary contract needs this, and a
        # plugin may be installed alone, so each ships its own byte-identical copy.
        "canonical": "plugins/cc_foundry/bin/write_skill_contract.py",
        "copies": [
            "plugins/cc_oss/bin/write_skill_contract.py",
            "plugins/cc_develop/bin/write_skill_contract.py",
            "plugins/cc_research/bin/write_skill_contract.py",
        ],
    },
    {
        # Every phased skill ends its compaction boundary by printing the contract's Boundary step and running the
        # optional foundry gate; the trailer was inlined per skill, and a plugin may be installed alone.
        "canonical": "plugins/cc_foundry/bin/compaction_boundary.py",
        "copies": [
            "plugins/cc_oss/bin/compaction_boundary.py",
            "plugins/cc_develop/bin/compaction_boundary.py",
            "plugins/cc_research/bin/compaction_boundary.py",
        ],
    },
    {
        # Both plugins ship the shared review workflow, which resolves its checkout's compaction state locally.
        "canonical": "plugins/cc_foundry/bin/project_state_dir.py",
        "copies": ["plugins/cc_develop/bin/project_state_dir.py"],
    },
    {
        # The review loop saves its checkpoint through the loading plugin's own copy of the store helper.
        "canonical": "plugins/cc_foundry/bin/session_store.py",
        "copies": ["plugins/cc_develop/bin/session_store.py"],
    },
    {
        # Every plugin's /setup merges its shipped permissions-{allow,deny}.json into ~/.claude/settings.json;
        # the jq filter each inlined drifted per plugin, and a plugin may be installed alone.
        "canonical": "plugins/cc_foundry/bin/merge_settings_permissions.py",
        "copies": [
            "plugins/cc_oss/bin/merge_settings_permissions.py",
            "plugins/cc_develop/bin/merge_settings_permissions.py",
            "plugins/cc_research/bin/merge_settings_permissions.py",
            "plugins/colab-session/bin/merge_settings_permissions.py",
            "plugins/jobs-runner/bin/merge_settings_permissions.py",
        ],
    },
    {
        # Appends staged `.rec` records to a growing ledger (plugins/CLAUDE.md §Growing Ledgers).
        # The shell form needs `rm`, which prompts on every append; a plugin may be installed alone.
        "canonical": "plugins/cc_foundry/bin/append_ledger.py",
        "copies": [
            "plugins/cc_oss/bin/append_ledger.py",
            "plugins/cc_develop/bin/append_ledger.py",
            "plugins/cc_research/bin/append_ledger.py",
        ],
    },
    {
        # Strips BiDi and control characters from external text bound for reports and fences untrusted content;
        # oss analyse cleans its saved thread report with it, and a plugin may be installed alone. develop, research
        # and colab-session fence external text through its one closing-marker neutraliser instead of private regexes.
        "canonical": "plugins/cc_foundry/bin/untrusted_wrap.py",
        "copies": [
            "plugins/cc_oss/bin/untrusted_wrap.py",
            "plugins/cc_develop/bin/untrusted_wrap.py",
            "plugins/cc_research/bin/untrusted_wrap.py",
            "plugins/colab-session/bin/_colab/untrusted_wrap.py",
        ],
    },
    {
        # Contributor-code scan, approval binding and contained runner: the oss review and resolve gates run PR code
        # through it, and a plugin may be installed alone, so the copy ships with each plugin that needs it.
        "canonical": "plugins/codex-rig/shared/untrusted_code_guard.py",
        "copies": [
            "plugins/cc_foundry/bin/untrusted_code_guard.py",
            "plugins/cc_oss/bin/untrusted_code_guard.py",
        ],
    },
    {
        # Dependency-declaration reader (PEP 508 requirement grammar, pip's requirements-file reading, name trust,
        # credential redaction): the guard and every environment provisioner read declarations through it, and a
        # plugin may be installed alone, so a copy sits beside each consumer.
        "canonical": "plugins/codex-rig/shared/_env_plan.py",
        "copies": [
            "plugins/cc_foundry/bin/_env_plan.py",
            "plugins/cc_oss/bin/_env_plan.py",
            "plugins/cc_develop/bin/_env_plan.py",
        ],
    },
    {
        # Gap-ledger schema owner: validates and appends a run's gaps.jsonl, carries gaps of an identical-head rerun
        # and checks the known-limits file. Review, resolve and remediate runs of each harness emit the ledger, and a
        # plugin may be installed alone, so each emitting plugin ships its own copy.
        "canonical": "plugins/cc_foundry/bin/gap_ledger.py",
        "copies": [
            "plugins/cc_oss/bin/gap_ledger.py",
            "plugins/codex-rig/shared/gap_ledger.py",
        ],
    },
    {
        # Prefixed copy, same rationale as cross-validation-protocol.md below: the gap-ledger contract for oss
        # review and resolve emitters.
        "canonical": "plugins/cc_foundry/skills/_shared/gap-ledger.md",
        "copies": [
            "plugins/cc_oss/skills/_shared/foundry--gap-ledger.md",
        ],
    },
    {
        # Adversarial-loop checker: appends rounds, prints the progress table and enforces the
        # repeat root-cause and third-occurrence rules. Codex owns the canonical source; without
        # a local copy a Claude loop runs ledger-less and those rules never fire.
        "canonical": "plugins/codex-rig/shared/adversarial_loop.py",
        "copies": [
            "plugins/cc_foundry/bin/adversarial_loop.py",
            "plugins/cc_oss/bin/adversarial_loop.py",
            "plugins/cc_develop/bin/adversarial_loop.py",
            "plugins/cc_research/bin/adversarial_loop.py",
        ],
    },
    {
        # Parses `--keep "..."` out of a skill's arguments. The inline `[[ =~ ]]` twin it
        # replaces reads ${BASH_REMATCH[1]}, which zsh leaves empty, so every skill that
        # accepts --keep needs this and a plugin may be installed alone.
        "canonical": "plugins/cc_foundry/bin/extract-keep-flag.py",
        "copies": [
            "plugins/cc_develop/bin/extract-keep-flag.py",
            "plugins/cc_research/bin/extract-keep-flag.py",
        ],
    },
    {
        # Generic boolean/value flag extraction from a skill's raw argument text. Every
        # plugin has skills that take flags, and a plugin may be installed alone.
        "canonical": "plugins/cc_oss/bin/parse-skill-flags.py",
        "copies": [
            "plugins/cc_foundry/bin/parse-skill-flags.py",
            "plugins/cc_research/bin/parse-skill-flags.py",
            "plugins/cc_develop/bin/parse-skill-flags.py",
        ],
    },
    {
        "canonical": "plugins/cc_foundry/hooks/agent-router.js",
        "copies": [
            "plugins/cc_oss/hooks/agent-router.js",
            "plugins/cc_develop/hooks/agent-router.js",
            "plugins/cc_research/hooks/agent-router.js",
        ],
    },
    {
        # Table-format detector consumed by all six enforce-*-header.js
        # hooks. Each caller requires it in a try/catch and fails open, so a
        # standalone plugin install missing its copy never breaks the
        # existing file-existence gate — but a stale copy would silently
        # drift the detection logic (MIN_TABLE_ROWS, boundary detection)
        # across plugins, so it still belongs in MANIFEST.
        "canonical": "plugins/cc_foundry/hooks/report-header-table.js",
        "copies": [
            "plugins/cc_oss/hooks/report-header-table.js",
            "plugins/cc_develop/hooks/report-header-table.js",
            "plugins/cc_research/hooks/report-header-table.js",
        ],
    },
    {
        # Every plugin ships the sentinel-read auto-allow hook so a standalone
        # install (e.g. cc_oss alone) still covers its own SKILL.md idioms.
        "canonical": "plugins/cc_foundry/hooks/sentinel-read-allow.js",
        "copies": [
            "plugins/cc_oss/hooks/sentinel-read-allow.js",
            "plugins/cc_develop/hooks/sentinel-read-allow.js",
            "plugins/cc_research/hooks/sentinel-read-allow.js",
            # codemap-py intentionally ships no copy: its hook helpers are
            # Python-only by contract, and the cc_foundry canonical covers all
            # Bash calls session-wide whenever cc_foundry is installed.
        ],
    },
    {
        # Manifest-driven sibling of the sentinel hook: matches a normalized
        # command hash against the plugin's own blueprint-manifest.json, so a
        # standalone install still auto-allows the verbatim bash its own skills
        # ship. The per-plugin blueprint-manifest.json files are generated by
        # build_blueprint_manifest.py and differ by design — never propagated.
        "canonical": "plugins/cc_foundry/hooks/blueprint-allow.js",
        "copies": [
            "plugins/cc_oss/hooks/blueprint-allow.js",
            "plugins/cc_develop/hooks/blueprint-allow.js",
            "plugins/cc_research/hooks/blueprint-allow.js",
            # codemap-py intentionally ships no copy, mirroring the sentinel
            # entry above: its hook helpers are Python-only by contract.
        ],
    },
    {
        # Guard-only counterpart to the two allow hooks above: it never grants,
        # it only forces a confirmation on writes to files that are named the
        # same in nearly every repository and costly to change unreviewed (CI
        # definitions, agent instructions, lockfiles, release metadata). Every
        # plugin ships it so a standalone install still carries the policy.
        "canonical": "plugins/cc_foundry/hooks/write-guard.js",
        "copies": [
            "plugins/cc_oss/hooks/write-guard.js",
            "plugins/cc_develop/hooks/write-guard.js",
            "plugins/cc_research/hooks/write-guard.js",
            # codemap-py intentionally ships no copy, mirroring the entries
            # above: its hook helpers are Python-only by contract.
        ],
    },
    {
        # SessionStart warning for a session still running a replaced plugin
        # version. Each copy checks only its own CLAUDE_PLUGIN_ROOT and names its
        # own plugin: plugins update independently, so one plugin's freshness
        # says nothing about another's. codemap-py intentionally ships no copy
        # (its hooks are Python-only by contract; a stale codemap-py stays
        # unreported until it gets a Python port), and bridge has no hook surface.
        "canonical": "plugins/cc_foundry/hooks/stale-plugin-check.js",
        "copies": [
            "plugins/cc_oss/hooks/stale-plugin-check.js",
            "plugins/cc_develop/hooks/stale-plugin-check.js",
            "plugins/cc_research/hooks/stale-plugin-check.js",
        ],
    },
    {
        # Stale-artifact healer. Every plugin whose skills create advisory
        # locks or git worktrees ships its own copy, because a skill may never
        # reach into a sibling plugin's bin/ (§Self-Contained _shared) and a
        # standalone install must still be able to recover from its own leaks.
        # codemap-py intentionally ships no copy: its hooks already implement a
        # tested TTL lock takeover of their own (LOCK_TTL_MS).
        "canonical": "plugins/cc_foundry/bin/heal_git_artifacts.py",
        "copies": [
            "plugins/cc_oss/bin/heal_git_artifacts.py",
            "plugins/cc_develop/bin/heal_git_artifacts.py",
            "plugins/cc_research/bin/heal_git_artifacts.py",
        ],
    },
    # Skills that create a worktree link it into .worktrees/; research creates none through these blocks.
    {
        "canonical": "plugins/cc_foundry/bin/worktree_alias.py",
        "copies": [
            "plugins/cc_oss/bin/worktree_alias.py",
            "plugins/cc_develop/bin/worktree_alias.py",
        ],
    },
    # --- Self-contained _shared (plugins/CLAUDE.md §Self-Contained _shared) ---
    # These six docs were previously READ OUT OF FOUNDRY'S TREE by sibling plugins
    # (via `resolve_shared_path.py foundry`, `dev_shared_resolve.py --foundry`, or
    # a $HOME/.claude/skills/_shared symlink). Every such reach-in made the feature
    # vanish on a standalone install — research lost R7 entirely that way. Each
    # consuming plugin now ships its own copy and resolves it with its OWN resolver;
    # these entries are what keep the copies byte-identical. Audit Check 27 fails
    # any new reach-in, so extend the copies list here instead of borrowing.
    #
    # One deliberate exception is NOT manifested: codemap-py's provider contracts
    # (claude-skills/_shared/codemap-{gates,context}.md). They have no value unless
    # codemap-py is installed, so every consumer wrapper resolves the ACTIVE install
    # at runtime (`resolve_shared_path.py codemap-py claude-skills/_shared`) and
    # degrades to its own fallback line otherwise. A frozen copy would drift
    # silently against whatever codemap-py version the user actually runs.
    {
        "canonical": "plugins/cc_foundry/skills/_shared/codex-delegation.md",
        "copies": [
            "plugins/cc_research/skills/_shared/codex-delegation.md",
            "plugins/cc_oss/skills/_shared/codex-delegation.md",
            "plugins/cc_develop/skills/_shared/codex-delegation.md",
        ],
    },
    {
        "canonical": "plugins/cc_foundry/skills/_shared/file-handoff-protocol.md",
        "copies": [
            "plugins/cc_oss/skills/_shared/file-handoff-protocol.md",
            "plugins/cc_develop/skills/_shared/file-handoff-protocol.md",
            "plugins/cc_research/skills/_shared/file-handoff-protocol.md",
        ],
    },
    {
        # Every `# loads: compaction-contract.md` marker in oss/develop/research pointed at a file
        # that only existed under foundry — a self-contained-_shared violation. Each plugin now
        # ships its own byte-identical copy.
        "canonical": "plugins/cc_foundry/skills/_shared/compaction-contract.md",
        "copies": [
            "plugins/cc_oss/skills/_shared/compaction-contract.md",
            "plugins/cc_develop/skills/_shared/compaction-contract.md",
            "plugins/cc_research/skills/_shared/compaction-contract.md",
        ],
    },
    {
        # Copies carry the source-plugin prefix (foundry--): a consumer plugin's
        # own _shared file can then never collide with (or be overwritten by) a
        # propagated copy of the same base name. Consumer references use the
        # prefixed name; the canonical keeps its bare name in cc_foundry.
        "canonical": "plugins/cc_foundry/skills/_shared/cross-validation-protocol.md",
        "copies": [
            "plugins/cc_oss/skills/_shared/foundry--cross-validation-protocol.md",
            "plugins/cc_develop/skills/_shared/foundry--cross-validation-protocol.md",
        ],
    },
    {
        "canonical": "plugins/cc_foundry/skills/_shared/terminal-summaries.md",
        "copies": [
            "plugins/cc_oss/skills/_shared/terminal-summaries.md",
        ],
    },
    {
        # Prefixed copy — same rationale as cross-validation-protocol.md above.
        "canonical": "plugins/cc_foundry/skills/_shared/quality-stack.md",
        "copies": [
            "plugins/cc_develop/skills/_shared/foundry--quality-stack.md",
        ],
    },
    {
        # Unprefixed copy: the quality-stack.md stub loads it by this literal basename in every plugin.
        "canonical": "plugins/cc_foundry/skills/_shared/progressive-review-loop.md",
        "copies": [
            "plugins/cc_develop/skills/_shared/progressive-review-loop.md",
        ],
    },
    # No installed rules/*.md entries belong here: the flat ~/.claude/rules/ namespace makes
    # cross-plugin copies collide, and per-plugin quality-gates variants legitimately differ.
    # This on-demand body is the explicit exception: Codex owns the canonical source and
    # every consuming plugin ships a byte-identical local copy, avoiding sibling runtime reads.
    {
        "canonical": "plugins/codex-rig/shared/adversarial-loop.md",
        "copies": [
            "plugins/cc_foundry/rules/_full/adversarial-loop.md",
            "plugins/cc_oss/rules/_full/adversarial-loop.md",
            "plugins/cc_develop/rules/_full/adversarial-loop.md",
            "plugins/cc_research/rules/_full/adversarial-loop.md",
        ],
    },
    {
        # Same rationale as adversarial-loop.md above: Codex owns the canonical
        # source, every consuming plugin ships a byte-identical local copy.
        "canonical": "plugins/codex-rig/shared/notebook-style.md",
        "copies": [
            "plugins/cc_foundry/rules/_full/notebook-style.md",
            "plugins/cc_research/skills/_shared/notebook-style.md",
            "plugins/cc_oss/skills/_shared/notebook-style.md",
        ],
    },
    {
        # Review depth by code path (FULL/LIGHT from codemap diff-impact + fn-blast).
        # oss:review and develop:review gate on the same verdict; each plugin must run
        # standalone, so develop ships a byte-identical copy instead of reading oss/bin.
        "canonical": "plugins/cc_oss/bin/review_impact_tier.py",
        "copies": [
            "plugins/cc_develop/bin/review_impact_tier.py",
        ],
    },
    {
        "canonical": "plugins/cc_foundry/skills/_shared/codex-prepass.md",
        "copies": [
            "plugins/cc_develop/skills/_shared/codex-prepass.md",
        ],
    },
    {
        # oss shipped a byte-identical copy of this resolver that was never manifested,
        # so it silently inherited foundry-specific internals (it scanned FOUNDRY's cache
        # for get_plugin_install_path.py). Both copies now derive their own plugin from
        # __file__; manifesting them keeps that true.
        # develop/research keep their own single-plugin resolvers for their own
        # _shared; they ship this pair only to resolve the active codemap-py
        # install (optional-provider contract, see the note above).
        "canonical": "plugins/cc_foundry/bin/resolve_shared_path.py",
        "copies": [
            "plugins/cc_oss/bin/resolve_shared_path.py",
            "plugins/cc_develop/bin/resolve_shared_path.py",
            "plugins/cc_research/bin/resolve_shared_path.py",
        ],
    },
    {
        "canonical": "plugins/cc_foundry/bin/get_plugin_install_path.py",
        "copies": [
            "plugins/cc_oss/bin/get_plugin_install_path.py",
            "plugins/cc_develop/bin/get_plugin_install_path.py",
            "plugins/cc_research/bin/get_plugin_install_path.py",
        ],
    },
    {
        "canonical": "plugins/cc_foundry/bin/resolve_plugin_root.py",
        "copies": [
            "plugins/cc_oss/bin/resolve_plugin_root.py",
            "plugins/cc_develop/bin/resolve_plugin_root.py",
            "plugins/cc_research/bin/resolve_plugin_root.py",
            "plugins/codemap-py/bin/resolve_plugin_root.py",
            "plugins/colab-session/bin/resolve_plugin_root.py",
            "plugins/jobs-runner/bin/resolve_plugin_root.py",
        ],
    },
    {
        "canonical": "plugins/cc_foundry/bin/render_plugin_root.py",
        "copies": [
            "plugins/cc_oss/bin/render_plugin_root.py",
            "plugins/cc_develop/bin/render_plugin_root.py",
            "plugins/cc_research/bin/render_plugin_root.py",
            "plugins/codemap-py/bin/render_plugin_root.py",
        ],
    },
    {
        # Blocks an agent from reading provider keys and secrets files; both plugins that rent compute ship it.
        "canonical": "plugins/jobs-runner/hooks/secret-guard.js",
        "copies": ["plugins/colab-session/hooks/secret-guard.js"],
    },
    {
        # Reads the user's answer to an exact question from a Codex rollout; both plugins that rent compute gate on it.
        "canonical": "plugins/colab-session/bin/codex_approval.py",
        "copies": ["plugins/jobs-runner/bin/codex_approval.py"],
    },
    {
        # Fallback `python` command: plugin bin/ sits after the system dirs on the Bash
        # PATH, so this runs only where no real `python` exists. Every plugin whose
        # skills call `python` ships it, so none depends on another plugin for it.
        "canonical": "plugins/cc_foundry/bin/python",
        "copies": [
            "plugins/cc_oss/bin/python",
            "plugins/cc_develop/bin/python",
            "plugins/cc_research/bin/python",
            "plugins/codemap-py/bin/python",
            "plugins/colab-session/bin/python",
            "plugins/jobs-runner/bin/python",
            "plugins/bridge_cc-codex/bin/python",
            "plugins/codex-rig/bin/python",
        ],
    },
    {
        "canonical": "plugins/cc_foundry/bin/python.cmd",
        "copies": [
            "plugins/cc_oss/bin/python.cmd",
            "plugins/cc_develop/bin/python.cmd",
            "plugins/cc_research/bin/python.cmd",
            "plugins/codemap-py/bin/python.cmd",
            "plugins/colab-session/bin/python.cmd",
            "plugins/jobs-runner/bin/python.cmd",
            "plugins/bridge_cc-codex/bin/python.cmd",
            "plugins/codex-rig/bin/python.cmd",
        ],
    },
    {
        "canonical": "plugins/cc_foundry/bin/review_inventory.py",
        "copies": ["plugins/cc_develop/bin/review_inventory.py"],
    },
    {
        # Bridge availability detector. Every consumer gates its bridge dispatch on this,
        # so every consumer must ship it: a shared file resolved through
        # ${CLAUDE_PLUGIN_ROOT} points at the *calling* plugin's bin/, and the caller is
        # not always foundry. cc_develop previously reached for foundry's copy and got a
        # missing path swallowed by the `|| echo absent` fallback, which silently disabled
        # the Codex pre-pass in every /develop skill.
        "canonical": "plugins/cc_foundry/bin/check_bridge.py",
        "copies": [
            "plugins/cc_oss/bin/check_bridge.py",
            "plugins/cc_develop/bin/check_bridge.py",
            "plugins/cc_research/bin/check_bridge.py",
        ],
    },
    {
        # Same rule applies to bin/ scripts: cc_develop/skills/debug used to invoke
        # this out of foundry's bin/ via a $_FOUNDRY_BIN path derived by stripping
        # `/skills/_shared` off the resolver output. Flaky-test isolation silently
        # disappeared without foundry installed.
        "canonical": "plugins/cc_foundry/bin/find-polluter.py",
        "copies": [
            "plugins/cc_develop/bin/find-polluter.py",
        ],
    },
    {
        # file -> canonical-module resolver, fed by `codemap-py query central`. Foundry's six
        # agent pre-flights need the same mapping oss:review already uses; re-implementing
        # match_module() in foundry would be a second copy of the exact drift this MANIFEST
        # exists to stop, and importing oss's copy is a forbidden cross-plugin runtime
        # dependency. Byte-identical copy is the only remaining shape.
        "canonical": "plugins/cc_oss/bin/resolve_centrality.py",
        "copies": [
            "plugins/cc_foundry/bin/resolve_centrality.py",
        ],
    },
    {
        # Per-agent deadline check that replaces waiting tools (ScheduleWakeup, ListAgents,
        # Monitor) after an Agent() spawn. foundry's shared spawn protocol prescribes it for
        # every foundry skill that spawns, develop's spawning skills use it too, and a plugin
        # may be installed alone, so each ships its own byte-identical copy rather than
        # reaching into oss's bin/.
        "canonical": "plugins/cc_oss/bin/agent_watch.py",
        "copies": [
            "plugins/cc_foundry/bin/agent_watch.py",
            "plugins/cc_develop/bin/agent_watch.py",
            "plugins/cc_research/bin/agent_watch.py",
        ],
    },
    {
        "canonical": "plugins/cc_oss/bin/run_record.py",
        "copies": ["plugins/cc_develop/bin/run_record.py"],
    },
    {
        # Private sentinel writer: removes whatever sits at a predictable ${TMPDIR} name, then creates
        # the file O_EXCL | O_NOFOLLOW with mode 0600, so a planted symlink or another user's file is
        # never written through. research's sentinel writers need it too, and a plugin may be
        # installed alone, so each ships its own byte-identical copy.
        "canonical": "plugins/cc_oss/bin/_sentinel_io.py",
        "copies": [
            "plugins/cc_research/bin/_sentinel_io.py",
            "plugins/cc_foundry/bin/_sentinel_io.py",
            "plugins/cc_develop/bin/_sentinel_io.py",
            "plugins/codemap-py/bin/_sentinel_io.py",
        ],
    },
    {
        # Shell-block front end of the private writer: skills call it instead of redirecting into a predictable
        # ${TMPDIR} sentinel, so a planted link, hard link, FIFO or stale file is replaced, never written through.
        "canonical": "plugins/cc_oss/bin/write_sentinel.py",
        "copies": [
            "plugins/cc_foundry/bin/write_sentinel.py",
            "plugins/cc_research/bin/write_sentinel.py",
            "plugins/cc_develop/bin/write_sentinel.py",
            "plugins/codemap-py/bin/write_sentinel.py",
        ],
    },
    {
        # PATH-only executable lookup and Windows .cmd argument quoting: review_impact_tier.py runs codemap-py
        # through it, and develop ships its own copy of that script, so it needs the helper beside it.
        # research resolves git and bash through it so a native Windows run never picks them from the cwd.
        # foundry's heal_git_artifacts.py (canonical, copied to every cc_* plugin) starts git through it.
        # The contributor-code guard needs it beside each copy, including the Codex canonical source.
        "canonical": "plugins/cc_oss/bin/_path_executable.py",
        "copies": [
            "plugins/bridge_cc-codex/bin/_path_executable.py",
            "plugins/cc_develop/bin/_path_executable.py",
            "plugins/cc_research/bin/_path_executable.py",
            "plugins/cc_foundry/bin/_path_executable.py",
            "plugins/codemap-py/bin/_path_executable.py",
            "plugins/codex-rig/shared/_path_executable.py",
            "plugins/colab-session/bin/_colab/_path_executable.py",
            "plugins/jobs-runner/bin/_jobs/_path_executable.py",
        ],
    },
    {
        # Release fixes: record, worktrees, pull request identity and landing proof. The Codex release skill calls it
        # instead of describing the same Git checks in prose; there it reads GitHub through its github_read.py.
        "canonical": "plugins/cc_oss/bin/release_fix_plan.py",
        "copies": ["plugins/codex-rig/shared/release_fix_plan.py"],
    },
    {
        # The findings store the script above imports; it ships beside it.
        "canonical": "plugins/cc_oss/bin/_release_findings.py",
        "copies": ["plugins/codex-rig/shared/_release_findings.py"],
    },
    {
        # SemVer classification rules for the develop:fix breaking-change gate. develop
        # used to glob oss's newest cache dir for this file — a sibling reach-in that the
        # self-contained _shared rule forbids and that silently read a stale or orphaned
        # oss version. develop ships its own copy and resolves it through its own tree.
        "canonical": "plugins/cc_oss/skills/_shared/semver-rules.md",
        "copies": [
            "plugins/cc_develop/skills/_shared/semver-rules.md",
        ],
    },
    {
        # Consumer codemap gate resolver. Identical logic in both plugins; the only
        # per-plugin difference (the currency-sentinel name) is injected by each
        # plugin's own wrapper (dev_codemap_gate.py / codemap-flag.py) via
        # --currency-prefix, never by editing this file.
        "canonical": "plugins/cc_develop/bin/codemap_resolve.py",
        "copies": [
            "plugins/cc_research/bin/codemap_resolve.py",
        ],
    },
    {
        # Each of these three plugins ships a rules/ directory that no installed
        # workflow used to deliver, so those rules were inert. Every plugin now
        # installs its own via /<plugin>:setup, and the delivery mechanism must be
        # identical everywhere — an ownership bug fixed in one copy but not the
        # others would let a sibling plugin delete a user's link. The canonical
        # lives in cc_develop (which owns the only test suite for it); foundry
        # keeps its own delivery in symlink_with_guard.py and is NOT a copy.
        "canonical": "plugins/cc_develop/bin/sync_rules.py",
        "copies": [
            "plugins/cc_oss/bin/sync_rules.py",
            "plugins/cc_research/bin/sync_rules.py",
        ],
    },
    {
        # The single registered Bash auto-allow hook. It calls the two decision
        # modules above as libraries in rank order, emits the first allow, and
        # records what both of them said. Every plugin registers its own, for the
        # same standalone-install reason the two modules are propagated.
        "canonical": "plugins/cc_foundry/hooks/allow-dispatch.js",
        "copies": [
            "plugins/cc_oss/hooks/allow-dispatch.js",
            "plugins/cc_develop/hooks/allow-dispatch.js",
            "plugins/cc_research/hooks/allow-dispatch.js",
        ],
    },
    {
        # Observation half of the audit log: one row per completed Bash call and
        # per session boundary. All four plugins write their own rows with nothing
        # coordinating them, so a stale copy would silently change the record
        # format on one plugin's rows only — exactly the drift this gate exists
        # to catch.
        "canonical": "plugins/cc_foundry/hooks/audit-close.js",
        "copies": [
            "plugins/cc_oss/hooks/audit-close.js",
            "plugins/cc_develop/hooks/audit-close.js",
            "plugins/cc_research/hooks/audit-close.js",
        ],
    },
    {
        # The record format itself. Its canonical serialization is a cross-language
        # contract with bin/verify_blueprint_audit.py, so two copies that disagree
        # would produce records whose hashes each other's verifier reports as
        # corrupt.
        "canonical": "plugins/cc_foundry/hooks/lib/audit-log.js",
        "copies": [
            "plugins/cc_oss/hooks/lib/audit-log.js",
            "plugins/cc_develop/hooks/lib/audit-log.js",
            "plugins/cc_research/hooks/lib/audit-log.js",
        ],
    },
    {
        # Reader for the log the three files above write, and the only component
        # permitted to delete one. Shipped everywhere so a standalone install can
        # read and prune its own records.
        "canonical": "plugins/cc_foundry/bin/verify_blueprint_audit.py",
        "copies": [
            "plugins/cc_oss/bin/verify_blueprint_audit.py",
            "plugins/cc_develop/bin/verify_blueprint_audit.py",
            "plugins/cc_research/bin/verify_blueprint_audit.py",
        ],
    },
]


def _differs(a: Path, b: Path) -> bool:
    """Return True if files differ in bytes or execute permissions, or either is unreadable/missing.

    Compare owner, group and other execute bits on POSIX, where each bit controls who can launch the copy.
    Native Windows does not record those bits reliably.

    Args:
        a: First file path.
        b: Second file path.

    Returns:
        True when the two files are not byte-identical.

    Examples:
        >>> _differs(Path("/nonexistent-a"), Path("/nonexistent-b"))
        True
    """
    try:
        if a.read_bytes() != b.read_bytes():
            return True
        return os.name != "nt" and (a.stat().st_mode & 0o111) != (b.stat().st_mode & 0o111)
    except OSError:
        return True


def check(root: Path, manifest: list[dict[str, object]]) -> list[str]:
    """Return a list of drift findings (empty when all copies match canonical).

    Args:
        root: Repository root the manifest paths are relative to.
        manifest: List of ``{"canonical": str, "copies": [str, ...]}`` entries.

    Returns:
        Human-readable finding strings, one per drifted or missing copy.
    """
    findings: list[str] = []
    for entry in manifest:
        canonical = root / str(entry["canonical"])
        if not canonical.is_file():
            findings.append(f"canonical missing: {entry['canonical']}")
            continue
        for rel in entry["copies"]:  # type: ignore[union-attr]
            copy = root / str(rel)
            if _differs(canonical, copy):
                findings.append(f"{rel} differs from canonical {entry['canonical']}")
    return findings


def apply(root: Path, manifest: list[dict[str, object]]) -> list[str]:
    """Copy each canonical over its copies; return the list of paths updated.

    Args:
        root: Repository root the manifest paths are relative to.
        manifest: List of ``{"canonical": str, "copies": [str, ...]}`` entries.

    Returns:
        Relative paths of copies that were rewritten.

    Raises:
        FileNotFoundError: Any canonical is missing or is not a file. No copy is rewritten if preflight fails.
    """
    missing = [str(entry["canonical"]) for entry in manifest if not (root / str(entry["canonical"])).is_file()]
    if missing:
        raise FileNotFoundError(f"canonical missing: {', '.join(missing)}")

    updated: list[str] = []
    for entry in manifest:
        canonical = root / str(entry["canonical"])
        for rel in entry["copies"]:  # type: ignore[union-attr]
            copy = root / str(rel)
            if _differs(canonical, copy):
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(canonical, copy)
                shutil.copymode(canonical, copy)
                updated.append(str(rel))
    return updated


def main(argv: list[str] | None = None) -> int:
    """Check or propagate shared files with ASCII status labels for legacy consoles."""
    parser = argparse.ArgumentParser(description="Sync byte-identical cross-plugin shared files")
    parser.add_argument("--apply", action="store_true", help="overwrite copies with canonical (default: check only)")
    parser.add_argument("--root", default=".", help="repository root (default: cwd)")
    args = parser.parse_args(argv)
    root = Path(args.root)

    if args.apply:
        try:
            updated = apply(root, MANIFEST)
        except FileNotFoundError as exc:
            print(f"SHARED-DRIFT: {exc}", file=sys.stderr)
            return 1
        if updated:
            print("\n".join(f"PROPAGATED: {u}" for u in updated))
        else:
            print("OK: all shared copies already in sync")
        return 0

    findings = check(root, MANIFEST)
    if findings:
        print("\n".join(f"SHARED-DRIFT: {f}" for f in findings))
        print("  fix: run `python plugins/cc_foundry/bin/propagate_shared.py --apply`")
        return 1
    print("OK: cross-plugin shared files in sync")
    return 0


if __name__ == "__main__":
    sys.exit(main())
