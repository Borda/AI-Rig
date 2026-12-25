# Install AI-Rig plugins for Claude Code, Codex, and/or OpenCode from the GitHub remote.
# Codex sync also mirrors this checkout's model defaults, workflow approval policy, and personal policy into $CODEX_HOME.
# OpenCode sync registers the npm package from its repository subdirectory, refreshes it to the GitHub
# remote head, verifies the installed version, installs its role agents, and writes the global
# delivery-principles instructions block through `setup`.
# Remote installs use pushed state — commit and push before running.
#
# Run from the project root:
#   make sync-all            # Claude + Codex + OpenCode scopes, plus standing Claude consent from an operator terminal or BRIDGE_OPERATOR_TOKEN (default target)
#   make sync-all APPROVE_CLAUDE_CONSENT=0  # leave standing consent unchanged
#   make sync-claude         # Claude scope only
#   make sync-codex          # Codex scope only
#   make sync-opencode       # OpenCode scope only
#   make sync-opencode OPENCODE_ADOPT_CLAUDE_INSTRUCTIONS=1  # also copy ~/.claude/CLAUDE.md into the global block
#   make preflight-sync     # check RTK availability without changing installations
#   make sync-codex APPROVE_CLAUDE_CONSENT=1  # explicitly record standing Claude transfer consent
#   make jobs-init           # jobs-runner providers: which are ready, and the commands to set up the others
#   make sync-claude JOBS_INIT=0  # never offer that setup after a sync
#   make clear-all           # teardown both scopes
#   make clear-claude        # teardown Claude scope only
#   make clear-codex         # teardown Codex scope only
#   make rig-check           # opencode-rig typecheck, format, tests, version, and package checks
#
# Requires GNU make (verified against GNU Make 3.81, the version Apple ships as /usr/bin/make;
# not BSD make). Every multi-statement recipe below is written the traditional portable way —
# explicit trailing `\` plus explicit `;` after every statement — rather than relying on the
# `.ONESHELL:` directive, which GNU Make 3.81 does not implement (confirmed empirically: state
# set on one un-continued recipe line does not survive to the next).
# Sync also requires RTK on PATH; install it before syncing: https://github.com/rtk-ai/rtk
#
# EXTERNAL_PLUGIN_TIMEOUT_SECONDS (env var, default 120) bounds every external
# marketplace/plugin command. There is no CLI-flag equivalent — set it in the environment:
#   EXTERNAL_PLUGIN_TIMEOUT_SECONDS=300 make sync-claude

SHELL := /bin/bash
.SHELLFLAGS := -ec
.NOTPARALLEL:
.DEFAULT_GOAL := sync-all

PLUGINS := foundry oss develop research codemap-py bridge colab-session jobs-runner
EXTERNAL_PLUGINS := caveman@caveman
# OpenCode installs one package straight from the repository subdirectory. The package is
# not on npm yet, so the Git specifier is the supported route; replace it with
# `opencode-rig@<version>` in opencode.jsonc once the first release is published.
OPENCODE_RIG_SPEC := github:Borda/AI-Rig\#main::path:plugins/opencode-rig
OPENCODE_RIG_MANIFEST := https://raw.githubusercontent.com/Borda/AI-Rig/main/plugins/opencode-rig/package.json
# `init` never overwrites an edited role agent; set this to 1 to replace stamped files.
OPENCODE_RIG_UPGRADE_AGENTS ?= 0
# `setup` refuses to shadow an existing ~/.claude/CLAUDE.md; set this to 1 to copy it into the
# global OpenCode instructions block instead.
OPENCODE_ADOPT_CLAUDE_INSTRUCTIONS ?= 0
MARKETPLACE := $(shell jq -r '.name' .claude-plugin/marketplace.json)
SETTINGS := $(HOME)/.claude/settings.json
KNOWN_MARKETPLACES := $(HOME)/.claude/plugins/known_marketplaces.json
INSTALLED_PLUGINS := $(HOME)/.claude/plugins/installed_plugins.json
CACHE_DIR := $(HOME)/.claude/plugins/cache
# Orphaned plugin versions (Claude Code writes .orphaned_at, epoch ms, when an install replaces them) are removed
# by sync-claude once the marker is at least this old; younger ones may still back a running session.
ORPHAN_MIN_AGE_HOURS ?= 24
PROJECT_DIR := $(shell pwd)
MARKETPLACE_REMOTE := $(shell git -C $(PROJECT_DIR) remote get-url origin 2>/dev/null | sed 's/\.git$$//')
CODEX_SYNC_SCRIPT := $(PROJECT_DIR)/plugins/codex-rig/scripts/sync_codex.py
CODEX_HOME_SYNC_SCRIPT := $(PROJECT_DIR)/scripts/sync_codex_session_policy.py
BRIDGE_CONSENT_SCRIPT := $(PROJECT_DIR)/plugins/bridge_cc-codex/bin/bridge_consent.py
BRIDGE_CONSENT_LAUNCHER := $(PROJECT_DIR)/plugins/bridge_cc-codex/bin/python
# Full sync approves standing consent by default; respect command-line and environment overrides.
# CONSENT_EXPLICIT records whether the operator set the value (command line or environment): an explicit opt-in
# without operator proof fails, the implicit full-sync default skips. sync-all forwards it to the sub-make, where its
# own re-passed APPROVE_CLAUDE_CONSENT would otherwise always look explicit.
ifeq ($(origin APPROVE_CLAUDE_CONSENT),undefined)
sync-all: APPROVE_CLAUDE_CONSENT = 1
CONSENT_EXPLICIT := 0
else
CONSENT_EXPLICIT := 1
endif
APPROVE_CLAUDE_CONSENT ?= 0
ifneq ($(APPROVE_CLAUDE_CONSENT),0)
ifneq ($(APPROVE_CLAUDE_CONSENT),1)
$(error APPROVE_CLAUDE_CONSENT must be 0 or 1)
endif
endif
TIMEOUT_RUNNER := $(PROJECT_DIR)/scripts/run_with_timeout.py
VERIFY_PLUGINS_SCRIPT := $(PROJECT_DIR)/scripts/verify_claude_plugins.py
JOBS_HELPER := $(PROJECT_DIR)/plugins/jobs-runner/bin/jobs_run.py
JOBS_LAUNCHER := $(PROJECT_DIR)/plugins/jobs-runner/bin/python
JOBS_INIT ?= 1
EXTERNAL_PLUGIN_TIMEOUT_SECONDS ?= 120

# Header hierarchy: double-line workflow, heavy section, thin stage.
# Sections indent two spaces; stages indent four. Usage: `@$(call stage,Text); \`.
# Rule of thumb: any section whose output runs past ~5 lines gets a banner; a
# short section (2-3 lines) keeps a plain `echo` so the banners stay meaningful.
# The body must stay on ONE line: GNU Make 3.81 keeps every newline inside a
# `define`, and a multi-line value would break the recipe's `\` continuation.
# Keep the text pure ASCII and free of commas and single quotes — macOS bash 3.2
# pads `%-58.58s` by bytes, so a multi-byte char shifts the right border.
WORKFLOW_RULE := ════════════════════════════════════════════════════════════
SECTION_RULE := ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
STAGE_RULE := ────────────────────────────────────────────────────────────
define workflow
printf '\n╔%s╗\n║ %-58.58s ║\n╚%s╝\n' '$(WORKFLOW_RULE)' '$(1)' '$(WORKFLOW_RULE)'
endef
define section
printf '\n  ┏%s┓\n  ┃ %-58.58s ┃\n  ┗%s┛\n' '$(SECTION_RULE)' '$(1)' '$(SECTION_RULE)'
endef
define stage
printf '\n    ┌%s┐\n    │ %-58.58s │\n    └%s┘\n' '$(STAGE_RULE)' '$(1)' '$(STAGE_RULE)'
endef
# Offered only to a person at a terminal: it asks which providers to add and prints the commands to run. It never
# signs in, and its failure never fails a sync. One line, as every define here.
define jobs_init_if_needed
if [ "$(JOBS_INIT)" = 1 ] && [ -t 0 ] && [ -t 1 ]; then "$(JOBS_LAUNCHER)" -I "$(JOBS_HELPER)" init --if-needed || true; fi
endef

.PHONY: sync-all sync-claude sync-codex sync-opencode clear-all clear-claude clear-codex \
        migrate-marketplace uninstall-claude-plugins refresh-ext-marketplace \
        update-ext-plugins register-marketplace install-claude-plugins prune-claude-cache \
        verify-claude-plugins warn-stale-claude-sessions \
        install-codex-plugins sync-codex-home-policy sync-codex-bridge-consent \
        register-opencode-rig update-opencode-rig verify-opencode-rig install-opencode-agents setup-opencode \
        banner-claude banner-codex banner-opencode preflight-sync \
        rig-install rig-typecheck rig-test rig-format rig-pack rig-check \
        prune-benchmarks prune-benchmarks-apply jobs-init

## Meta targets ---------------------------------------------------------------

# Codex sync uses an explicit success chain, including under make -k; Claude stages
# run only after preflight succeeds, with their existing order retained. sync-all deliberately runs both
# phases regardless of either's outcome and aggregates the failure at the end,
# instead of a codex-phase failure silently discarding an earlier claude-phase
# failure count (which is what sync.sh's bare `set -e` does today).
#
# One banner per section only. `banner-claude`/`banner-codex` are ordinary
# prerequisites, not recipe lines, because a target's own recipe runs *after* its
# prerequisites — the banner has to precede the stages it heads. `.NOTPARALLEL:`
# above keeps prerequisite order left-to-right. sync-all prints its own banner and
# then inherits the section banners from the sub-makes it invokes.
banner-claude:
	@$(call section,Claude sync - marketplace + plugins)

banner-codex:
	@$(call section,Codex sync - plugins + session policy)

banner-opencode:
	@$(call section,OpenCode sync - refresh package + role agents)

preflight-sync:
	@command -v rtk >/dev/null 2>&1 || { \
		echo "RTK is required for sync. Install RTK and put rtk on PATH: https://github.com/rtk-ai/rtk" >&2; \
		exit 1; \
	}

sync-all: preflight-sync
	@$(call workflow,Full sync - Claude + Codex + OpenCode scopes); \
	status=0; \
	JOBS_INIT=0 $(MAKE) sync-claude || status=1; \
	JOBS_INIT=0 $(MAKE) sync-codex APPROVE_CLAUDE_CONSENT=$(APPROVE_CLAUDE_CONSENT) CONSENT_EXPLICIT=$(CONSENT_EXPLICIT) || status=1; \
	$(MAKE) sync-opencode || status=1; \
	if [ $$status -ne 0 ]; then \
		echo "⚠ sync-all finished with failures — see output above"; \
	else \
		echo "✓ sync-all complete"; \
	fi; \
	$(call jobs_init_if_needed); \
	exit $$status

sync-claude: preflight-sync
	@$(MAKE) banner-claude migrate-marketplace uninstall-claude-plugins refresh-ext-marketplace update-ext-plugins register-marketplace install-claude-plugins verify-claude-plugins prune-claude-cache warn-stale-claude-sessions && \
	echo "✓ Claude sync complete"
	@$(call jobs_init_if_needed)

sync-codex: preflight-sync banner-codex
	@$(MAKE) install-codex-plugins && \
	$(MAKE) sync-codex-home-policy && \
	$(MAKE) sync-codex-bridge-consent && \
	echo "✓ Codex sync complete"
	@$(call jobs_init_if_needed)

# The helper's own walk: it only lists, so it rents and removes nothing.
jobs-init:
	@"$(JOBS_LAUNCHER)" -I "$(JOBS_HELPER)" init

# The OpenCode registration belongs to opencode.json(c), not to this Makefile: `plugin add`
# is idempotent and writes the Git specifier into the global config, so other checkouts load
# it too. The checked-in project entry is what makes this repository use it without that.
# Skills are registered by the loaded package, while role agents and the instructions block come
# from this checkout, so the two halves only agree when the checkout matches the pushed package.
sync-opencode: preflight-sync banner-opencode
	@$(MAKE) register-opencode-rig && \
	$(MAKE) update-opencode-rig && \
	$(MAKE) verify-opencode-rig && \
	$(MAKE) install-opencode-agents && \
	$(MAKE) setup-opencode && \
	echo "✓ OpenCode sync complete" && \
	echo "  – restart running OpenCode sessions to load the refreshed plugin and skills"

register-opencode-rig:
	@command -v opencode >/dev/null 2>&1 || { \
		echo "OpenCode CLI is required for sync. Install it and put opencode on PATH: https://opencode.ai" >&2; \
		exit 1; \
	}; \
	command -v curl >/dev/null 2>&1 || { \
		echo "curl is required to verify the pushed package before registering it." >&2; \
		exit 1; \
	}; \
	remote_manifest=$$(curl -fsS --max-time 20 "$(OPENCODE_RIG_MANIFEST)" 2>/dev/null) || { \
		echo "plugins/opencode-rig is not on main yet — commit and push it before syncing." >&2; \
		exit 1; \
	}; \
	remote_version=$$(jq -r '.version // ""' <<<"$$remote_manifest" 2>/dev/null); \
	local_version=$$(jq -r '.version // ""' "$(OPENCODE_RIG_DIR)/package.json" 2>/dev/null); \
	if [ -n "$$remote_version" ] && [ -n "$$local_version" ] && [ "$$remote_version" != "$$local_version" ]; then \
		echo "  ✗ this checkout has opencode-rig $$local_version, GitHub main has $$remote_version" >&2; \
		echo "    skills load from GitHub, role agents and instructions from this checkout;" >&2; \
		echo "    commit and push (or pull) so both halves install one version, then rerun." >&2; \
		exit 1; \
	fi; \
	$(call stage,Register OpenCode Rig from GitHub); \
	python3 "$(TIMEOUT_RUNNER)" --timeout-seconds "$(EXTERNAL_PLUGIN_TIMEOUT_SECONDS)" --label "opencode-rig registration" -- opencode plugin add "$(OPENCODE_RIG_SPEC)"

# `plugin add` only writes the configuration entry: an already-recorded spec is left alone, so the
# cached Git package keeps the commit it was first installed from and the plugin-loaded skills stay
# frozen there. `plugin update` is what moves that pin to the branch head; it targets the configured
# specifier, since the package name is not a configured target.
# A service still running the previous OpenCode CLI reports the Git package in a shape the current
# CLI does not recognise, so `plugin update` answers "Plugin is not configured" even though the
# registration is intact. That is a stale service, not a missing plugin: restart the service once
# and retry. A service that already matches the CLI is left running, so no session is interrupted
# for an update that would have succeeded anyway.
# `service restart` returns as soon as the new service listens, before it has loaded the plugin
# configuration, so an immediate retry answers "Plugin is not configured" a second time (observed:
# the first retry after a restart fails, one made about 3 seconds later succeeds). The retry
# therefore polls until the service reports the plugin, and fails only when that never happens.
update-opencode-rig:
	@$(call stage,Refresh OpenCode Rig to the GitHub head); \
	run_update() { python3 "$(TIMEOUT_RUNNER)" --timeout-seconds "$(EXTERNAL_PLUGIN_TIMEOUT_SECONDS)" --label "opencode-rig update" -- opencode plugin update "$(OPENCODE_RIG_SPEC)"; }; \
	if update_output=$$(run_update 2>&1); then \
		printf '%s\n' "$$update_output"; \
	else \
		printf '%s\n' "$$update_output" >&2; \
		case "$$update_output" in \
			*"Plugin is not configured"*) \
				echo "  - background service predates this OpenCode CLI; restarting it and retrying the refresh" >&2; \
				python3 "$(TIMEOUT_RUNNER)" --timeout-seconds "$(EXTERNAL_PLUGIN_TIMEOUT_SECONDS)" --label "opencode-rig service restart" -- opencode service restart || exit 1; \
				attempt=1; \
				while :; do \
					if retry_output=$$(run_update 2>&1); then printf '%s\n' "$$retry_output"; break; fi; \
					case "$$retry_output" in \
						*"Plugin is not configured"*) \
							if [ "$$attempt" -ge 8 ]; then printf '%s\n' "$$retry_output" >&2; exit 1; fi; \
							attempt=$$((attempt + 1)); sleep 2 ;; \
						*) printf '%s\n' "$$retry_output" >&2; exit 1 ;; \
					esac; \
				done ;; \
			*) exit 1 ;; \
		esac; \
	fi

# A cache install, a stale install record, and an unreachable remote can each report success while
# the plugin still loads older skills, so compare the version of the cached package a new session
# loads with the pushed one and fail instead of printing a completion line over a stale package.
# `opencode plugin list` can trail a fresh update until the server reconciles, and a published
# registry version has no commit at all, so the installed copy is the signal.
verify-opencode-rig:
	@$(call stage,Verify installed opencode-rig is the pushed one); \
	listed=$$(opencode plugin list 2>/dev/null | awk '$$1 == "opencode-rig" { print $$2; exit }'); \
	if [ -z "$$listed" ]; then \
		echo "  ✗ opencode-rig is not registered → opencode plugin add '$(OPENCODE_RIG_SPEC)'" >&2; \
		exit 1; \
	fi; \
	manifest=$$(curl -fsS --max-time 20 "$(OPENCODE_RIG_MANIFEST)" 2>/dev/null) || { \
		echo "  ⚠ cannot reach $(OPENCODE_RIG_MANIFEST) — skipped the version comparison"; \
		exit 0; \
	}; \
	remote_version=$$(jq -r '.version // ""' <<<"$$manifest" 2>/dev/null); \
	installed_version=""; \
	case "$$listed" in \
		*.*.*) installed_version="$$listed" ;; \
		*) \
			installed=$$(ls -t "$(OPENCODE_CACHE_DIR)"/npm/*/*/node_modules/opencode-rig/package.json 2>/dev/null | head -1); \
			if [ -n "$$installed" ]; then installed_version=$$(jq -r '.version // ""' "$$installed" 2>/dev/null); fi \
			;; \
	esac; \
	if [ -z "$$remote_version" ] || [ -z "$$installed_version" ]; then \
		echo "  ⚠ could not read both versions — skipped the comparison"; \
		exit 0; \
	fi; \
	if [ "$$installed_version" != "$$remote_version" ]; then \
		echo "  ✗ installed opencode-rig is $$installed_version, GitHub main publishes $$remote_version" >&2; \
		echo "    → opencode plugin update '$(OPENCODE_RIG_SPEC)' (then restart the session)" >&2; \
		exit 1; \
	fi; \
	echo "  ✓ opencode-rig $$installed_version is the version GitHub main publishes"

# `plugin add` caches the package for loading but does not link its bin on PATH, so the
# CLI runs from this checkout. Role cards are packaged assets: sync from pushed state
# only (commit and push first), exactly like every other install target here. A card the
# package no longer ships is removed only while it still carries an unedited stamp.
install-opencode-agents:
	@command -v node >/dev/null 2>&1 || { \
		echo "Node.js 20 or newer is required to install the role agents: https://nodejs.org" >&2; \
		exit 1; \
	}; \
	args="--agents-only --prune-extra"; \
	if [ "$(OPENCODE_RIG_UPGRADE_AGENTS)" = "1" ]; then args="--agents-only --upgrade --prune-extra"; fi; \
	node "$(OPENCODE_RIG_DIR)/bin/opencode-rig.mjs" init $$args

# `setup` is the full installation: role agents, the permission-rule merge, and the global
# delivery-principles instructions block. It is idempotent, so sync runs it after the agents.
setup-opencode:
	@command -v node >/dev/null 2>&1 || { \
		echo "Node.js 20 or newer is required to set up opencode-rig: https://nodejs.org" >&2; \
		exit 1; \
	}; \
	args=""; \
	if [ "$(OPENCODE_ADOPT_CLAUDE_INSTRUCTIONS)" = "1" ]; then args="--adopt-claude-instructions"; fi; \
	$(call stage,Write global OpenCode instructions); \
	node "$(OPENCODE_RIG_DIR)/bin/opencode-rig.mjs" setup $$args

clear-all:
	@$(call workflow,Full teardown - Claude + Codex scopes); \
	status=0; \
	$(MAKE) clear-claude || status=1; \
	$(MAKE) clear-codex || status=1; \
	echo "✓ Cleared (managed plugins uninstalled; marketplace registrations + caveman left in place)"; \
	exit $$status

## Claude-side targets ---------------------------------------------------------

clear-claude:
	@$(call section,Claude teardown - uninstall marketplace plugins); \
	for p in $(PLUGINS); do \
		claude plugin uninstall "$$p@$(MARKETPLACE)" 2>/dev/null && echo "  ✓ uninstalled $$p" || echo "  – $$p not installed, skipping"; \
	done; \
	echo "✓ Claude plugins cleared"

migrate-marketplace:
	@echo "Migrating stale marketplace registrations..."; \
	while IFS= read -r stale; do \
		stale="$${stale%$$'\r'}"; \
		[[ -z "$$stale" ]] && continue; \
		echo "Migrating marketplace '$$stale' → '$(MARKETPLACE)'..."; \
		if [[ -d "$(CACHE_DIR)/$$stale" && ! -d "$(CACHE_DIR)/$(MARKETPLACE)" ]]; then \
			mv "$(CACHE_DIR)/$$stale" "$(CACHE_DIR)/$(MARKETPLACE)"; \
			echo "  ✓ cache dir renamed"; \
		elif [[ -d "$(CACHE_DIR)/$$stale" ]]; then \
			rm -rf "$(CACHE_DIR)/$$stale"; \
			echo "  ✓ stale cache dir removed"; \
		fi; \
		tmp=$$(mktemp); \
		jq --arg old "$$stale" --arg new "$(MARKETPLACE)" '.[$$new] = .[$$old] | del(.[$$old])' "$(KNOWN_MARKETPLACES)" > "$$tmp" && mv "$$tmp" "$(KNOWN_MARKETPLACES)"; \
		tmp=$$(mktemp); \
		jq --arg old "$$stale" --arg new "$(MARKETPLACE)" '.plugins = (.plugins | with_entries(.key |= gsub($$old; $$new)) | walk(if type == "string" then gsub($$old; $$new) else . end))' "$(INSTALLED_PLUGINS)" > "$$tmp" && mv "$$tmp" "$(INSTALLED_PLUGINS)"; \
		tmp=$$(mktemp); \
		jq --arg old "$$stale" --arg new "$(MARKETPLACE)" 'del(.extraKnownMarketplaces[$$old]) | walk(if type == "string" then gsub($$old; $$new) elif type == "object" then with_entries(.key |= gsub($$old; $$new)) else . end)' "$(SETTINGS)" > "$$tmp" && mv "$$tmp" "$(SETTINGS)"; \
		echo "  ✓ registries updated ($$stale → $(MARKETPLACE))"; \
	done < <(jq -r --arg path "$(PROJECT_DIR)" --arg new "$(MARKETPLACE)" 'to_entries | map(select(.value.source.path == $$path and .key != $$new)) | .[].key' "$(KNOWN_MARKETPLACES)")

uninstall-claude-plugins:
	@$(call stage,Uninstall existing plugins); \
	for p in $(PLUGINS); do \
		claude plugin uninstall "$$p@$(MARKETPLACE)" 2>/dev/null && echo "  ✓ uninstalled $$p" || echo "  – $$p not installed, skipping"; \
	done

refresh-ext-marketplace:
	@echo "Refreshing external plugin marketplaces..."; \
	if ! python3 "$(TIMEOUT_RUNNER)" --timeout-seconds "$(EXTERNAL_PLUGIN_TIMEOUT_SECONDS)" --label "caveman marketplace registration" -- claude plugin marketplace add JuliusBrussee/caveman 2>/dev/null; then \
		echo "  ⚠ caveman marketplace registration failed or timed out; trying the existing registration"; \
	fi; \
	if python3 "$(TIMEOUT_RUNNER)" --timeout-seconds "$(EXTERNAL_PLUGIN_TIMEOUT_SECONDS)" --label "caveman marketplace refresh" -- claude plugin marketplace update caveman 2>/dev/null; then \
		echo "  ✓ caveman refreshed"; \
	else \
		external_status=$$?; \
		if [[ $$external_status -eq 124 ]]; then \
			echo "  ⚠ caveman refresh timed out after $(EXTERNAL_PLUGIN_TIMEOUT_SECONDS)s"; \
		else \
			echo "  ⚠ caveman refresh failed (offline?)"; \
		fi; \
	fi

# Gate on marketplace-refresh success dropped intentionally (blueprint constraint 7,
# no test coverage found) — always attempts reinstall regardless of refresh outcome.
update-ext-plugins:
	@echo "Updating external plugins..."; \
	for p in $(EXTERNAL_PLUGINS); do \
		if python3 "$(TIMEOUT_RUNNER)" --timeout-seconds "$(EXTERNAL_PLUGIN_TIMEOUT_SECONDS)" --label "$$p uninstall" -- claude plugin uninstall "$$p" 2>/dev/null; then \
			echo "  ✓ uninstalled $$p"; \
		else \
			external_status=$$?; \
			if [[ $$external_status -eq 124 ]]; then \
				echo "  ⚠ $$p uninstall timed out; skipping reinstall"; \
				continue; \
			fi; \
			echo "  – $$p not installed, skipping uninstall"; \
		fi; \
		if python3 "$(TIMEOUT_RUNNER)" --timeout-seconds "$(EXTERNAL_PLUGIN_TIMEOUT_SECONDS)" --label "$$p install" -- claude plugin install "$$p"; then \
			identity=$$(jq -r --arg plugin "$$p" '(.plugins[$$plugin] // []) | sort_by(.lastUpdated // "") | last // {} | [(.version // "unknown"), (.gitCommitSha // "unknown")] | @tsv' "$(INSTALLED_PLUGINS)" 2>/dev/null || printf 'unknown\tunknown'); \
			version="$${identity%%$$'\t'*}"; \
			revision="$${identity#*$$'\t'}"; \
			[[ "$$revision" != "unknown" ]] && revision="$${revision:0:12}"; \
			echo "  ✓ $$p: version $$version, revision $$revision"; \
		else \
			external_status=$$?; \
			if [[ $$external_status -eq 124 ]]; then \
				echo "  ✗ $$p install timed out after $(EXTERNAL_PLUGIN_TIMEOUT_SECONDS)s"; \
			else \
				echo "  ✗ $$p install failed"; \
			fi; \
		fi; \
	done

register-marketplace:
	@$(call stage,Register marketplace - GitHub source to versioned cache); \
	LOCAL_SHA=$$(git -C "$(PROJECT_DIR)" rev-parse HEAD 2>/dev/null); \
	REMOTE_SHA=$$(git ls-remote -- "$(MARKETPLACE_REMOTE)" HEAD 2>/dev/null | awk '{print $$1}'); \
	if [ -z "$$REMOTE_SHA" ]; then \
		echo "  ⚠ cannot reach $(MARKETPLACE_REMOTE) — skipping SHA check (offline or auth?)"; \
	elif [ "$$LOCAL_SHA" != "$$REMOTE_SHA" ]; then \
		echo "  ┌──────────────────────────────────────────────────────────────"; \
		echo "  │ ⚠ LOCAL ≠ REMOTE — cache will install the REMOTE commit, not your local work"; \
		echo "  │   local  HEAD: $$LOCAL_SHA"; \
		echo "  │   remote HEAD: $$REMOTE_SHA"; \
		echo "  │   → commit + push first, or these plugins install a stale/different version"; \
		echo "  └──────────────────────────────────────────────────────────────"; \
	fi; \
	claude plugin marketplace remove "$(MARKETPLACE)" 2>/dev/null || true; \
	claude plugin marketplace add "$(MARKETPLACE_REMOTE)"

# `claude plugin uninstall` only marks a replaced version dir with `.orphaned_at`; nothing ever deletes it. A session
# started before the replacement still reads its skill files from that dir, so only markers older than
# ORPHAN_MIN_AGE_HOURS are pruned, and a dir any install record still names is always kept.
prune-claude-cache:
	@$(call stage,Prune orphaned plugin cache versions); \
	now_ms=$$(( $$(date +%s) * 1000 )); \
	min_age_ms=$$(( $(ORPHAN_MIN_AGE_HOURS) * 3600 * 1000 )); \
	if ! installed=$$(jq -r '.plugins // {} | to_entries[] | .value[]? | .installPath // empty' "$(INSTALLED_PLUGINS)" 2>/dev/null); then \
		echo "  ⚠ cannot read $(INSTALLED_PLUGINS); pruning skipped so no installed version dir is removed"; \
		exit 0; \
	fi; \
	pruned=0; \
	for marker in "$(CACHE_DIR)/$(MARKETPLACE)"/*/*/.orphaned_at; do \
		[[ -f "$$marker" ]] || continue; \
		dir="$${marker%/.orphaned_at}"; \
		label="$${dir#$(CACHE_DIR)/}"; \
		if grep -Fxq -- "$$dir" <<<"$$installed"; then echo "  – kept $$label (still installed)"; continue; fi; \
		stamp=$$(tr -cd '0-9' < "$$marker"); \
		if [[ -z "$$stamp" ]]; then echo "  – kept $$label (unreadable marker)"; continue; fi; \
		if (( $${#stamp} <= 10 )); then stamp=$$(( stamp * 1000 )); fi; \
		if (( now_ms - stamp < min_age_ms )); then echo "  – kept $$label (orphaned under $(ORPHAN_MIN_AGE_HOURS)h ago)"; continue; fi; \
		rm -rf -- "$$dir"; \
		pruned=$$(( pruned + 1 )); \
		echo "  ✓ removed $$label"; \
	done; \
	echo "  $$pruned orphaned version dir(s) removed"

# Folds install + purge + setup-skills into one target (blueprint constraint 4) — one
# shell invocation, so the bridge-purge guard (constraint 6) and the try-all-then-report
# contract (constraint 3) both stay local bash state, no relay file needed.
install-claude-plugins:
	@$(call stage,Install marketplace plugins); \
	BRIDGE_INSTALLED=false; \
	FAILED_INSTALLS=0; \
	for p in $(PLUGINS); do \
		if claude plugin install "$$p@$(MARKETPLACE)"; then \
			identity=$$(jq -r --arg plugin "$$p@$(MARKETPLACE)" '(.plugins[$$plugin] // []) | sort_by(.lastUpdated // "") | last // {} | [(.version // "unknown"), (.gitCommitSha // "unknown")] | @tsv' "$(INSTALLED_PLUGINS)" 2>/dev/null || printf 'unknown\tunknown'); \
			version="$${identity%%$$'\t'*}"; \
			revision="$${identity#*$$'\t'}"; \
			[[ "$$revision" != "unknown" ]] && revision="$${revision:0:12}"; \
			echo "  ✓ $$p@$(MARKETPLACE): version $$version, revision $$revision"; \
			if [[ "$$p" == "bridge" ]]; then \
				BRIDGE_INSTALLED=true; \
			fi; \
		else \
			echo "  ✗ $$p@$(MARKETPLACE) install failed"; \
			FAILED_INSTALLS=$$((FAILED_INSTALLS + 1)); \
		fi; \
	done; \
	PURGE_PLUGINS=(ponytail@ponytail); \
	if $$BRIDGE_INSTALLED; then \
		PURGE_PLUGINS+=(codex@openai-codex); \
	fi; \
	echo "Purging retired plugins..."; \
	for p in "$${PURGE_PLUGINS[@]}"; do \
		if claude plugin uninstall "$$p" 2>/dev/null; then \
			echo "  ✓ purged $$p"; \
		else \
			echo "  – $$p not installed, nothing to purge"; \
		fi; \
	done; \
	$(call stage,Initialize installed plugin setup skills); \
	for p in $(PLUGINS); do \
		install_path=$$(jq -r --arg plugin "$$p@$(MARKETPLACE)" '(.plugins[$$plugin] // []) | map(select(.installPath?)) | sort_by(.installedAt // "") | last // {} | .installPath // ""' "$(INSTALLED_PLUGINS)"); \
		if [[ -z "$$install_path" ]]; then \
			echo "  – $$p not installed, skipping setup"; \
			continue; \
		fi; \
		if [[ "$$p" == "bridge" ]]; then \
			bridge_doctor="$$install_path/bin/bridge_diagnose.py"; \
			if [[ ! -f "$$bridge_doctor" || -L "$$bridge_doctor" ]]; then \
				echo "  ✗ bridge static diagnosis is incomplete or linked" >&2; \
				exit 1; \
			fi; \
			if ! python_version=$$(python3 --version 2>&1); then \
				echo "  ✗ bridge requires Python 3.10 or newer" >&2; \
				exit 1; \
			fi; \
			if [[ ! "$$python_version" =~ Python[[:space:]]+([0-9]+)\.([0-9]+) ]]; then \
				echo "  ✗ bridge requires Python 3.10 or newer" >&2; \
				exit 1; \
			fi; \
			if (( BASH_REMATCH[1] < 3 || (BASH_REMATCH[1] == 3 && BASH_REMATCH[2] < 10) )); then \
				echo "  ✗ bridge requires Python 3.10 or newer; found $$python_version" >&2; \
				exit 1; \
			fi; \
			if command -v codex >/dev/null 2>&1; then \
				bridge_direction="codex"; \
			else \
				echo "  – codex CLI not found; bridge diagnosis covers the claude direction only"; \
				bridge_direction="claude"; \
			fi; \
			if ! bridge_diagnosis=$$(python3 "$$bridge_doctor" --direction "$$bridge_direction"); then \
				echo "  ✗ bridge static diagnosis command failed" >&2; \
				exit 1; \
			fi; \
			if ! jq -e '(.ok == true and .live == false and .payload.complete == true)' <<<"$$bridge_diagnosis" >/dev/null; then \
				echo "  ✗ bridge static diagnosis failed" >&2; \
				exit 1; \
			fi; \
			echo "  ✓ bridge static diagnosis passed; no provider call made"; \
			continue; \
		fi; \
		setup_skill=""; \
		for candidate in "$$install_path/skills/setup/SKILL.md" "$$install_path/claude-skills/setup/SKILL.md"; do \
			if [[ -f "$$candidate" ]]; then \
				setup_skill="$$candidate"; \
				break; \
			fi; \
		done; \
		if [[ -z "$$setup_skill" ]]; then \
			echo "  – $$p has no setup skill, skipping"; \
			continue; \
		fi; \
		echo "  → $$p:setup"; \
		CLAUDE_PLUGIN_ROOT="$$install_path" claude --print --output-format text \
			--append-system-prompt "Your output is printed directly in a plain terminal. Format all reports as plain text with short labels and indented lists. Do not use Markdown headings, emphasis markers, backticks, fenced code blocks, tables, or Markdown links. Write paths, commands, and URLs literally. Preserve all required report content." \
			"/$$p:setup --approve"; \
	done; \
	if [ "$$FAILED_INSTALLS" -gt 0 ]; then \
		echo "⚠ Done with $$FAILED_INSTALLS failed install(s) — rerun after checking network and marketplace access"; \
		exit 1; \
	fi; \
	echo "✓ Done"

# Several steps above tolerate failure on purpose (an uninstall reported as "not installed", an external refresh that
# may be offline), so a plugin could end on an older version while every step printed success. This compares every
# install record (user scope and any project/local scope) with the version the freshly registered marketplace clone
# declares, and that clone's HEAD with the remote's, and fails the sync on any mismatch. External plugins are
# report-only, keeping update-ext-plugins non-fatal for offline runs.
verify-claude-plugins:
	@$(call stage,Verify installed versions match the marketplace); \
	python3 "$(VERIFY_PLUGINS_SCRIPT)" verify \
		--installed "$(INSTALLED_PLUGINS)" \
		--known-marketplaces "$(KNOWN_MARKETPLACES)" \
		--marketplace "$(MARKETPLACE)" \
		--plugins $(PLUGINS) \
		--report-only $(EXTERNAL_PLUGINS) \
		--expect-remote "$(MARKETPLACE_REMOTE)"

# A Claude Code process keeps the plugin versions it loaded at start, so every session started before this install
# still runs the old copies until restarted. Warning only: the install itself succeeded, and only the user can restart
# those sessions. Hosts without `ps` (native Windows) print nothing.
warn-stale-claude-sessions:
	@python3 "$(VERIFY_PLUGINS_SCRIPT)" sessions --installed "$(INSTALLED_PLUGINS)"

## Codex-side targets ----------------------------------------------------------

clear-codex:
	@$(call section,Codex teardown - clear plugins); \
	python3 "$(CODEX_SYNC_SCRIPT)" clear; \
	echo "✓ Codex plugins cleared"

# --codex-ref/--no-clean/--no-codex-global-agents dropped (blueprint constraint 2):
# always tracks the default branch, always cleans before reinstalling, always
# installs the global-instructions block.
install-codex-plugins:
	@# sync_codex.py uses a filtered sparse clone and migrates older full marketplace checkouts.
	@$(call stage,Install Codex plugins from default branch); \
	python3 "$(CODEX_SYNC_SCRIPT)" install

sync-codex-home-policy:
	@python3 "$(CODEX_HOME_SYNC_SCRIPT)" \
		--source-config "$(PROJECT_DIR)/.codex/config.toml" \
		--source-policy "$(PROJECT_DIR)/.codex/global-session-policy.md" \
		--codex-home "$${CODEX_HOME:-$$HOME/.codex}"

# Consent follows policy sync so its exact block survives the next ordinary sync.
# The grant needs operator proof (terminal or BRIDGE_OPERATOR_TOKEN from issue-token); without either the implicit
# full-sync default is skipped so a piped or scripted full sync still succeeds, while an explicit
# APPROVE_CLAUDE_CONSENT=1 fails so a requested grant never silently does nothing. The terminal probe runs the helper's own
# predicate through the launcher: bash `[ -t ]` can disagree with native Windows Python under mintty. Probe exit 3 =
# no terminal; any other failure falls through so the grant reports it.
sync-codex-bridge-consent:
	@if [ "$(APPROVE_CLAUDE_CONSENT)" = "0" ]; then \
		echo "  – Claude transfer consent unchanged (opt in with APPROVE_CLAUDE_CONSENT=1)"; \
		exit 0; \
	fi; \
	if [ -z "$${BRIDGE_OPERATOR_TOKEN:-}" ]; then \
		probe=0; \
		"$(BRIDGE_CONSENT_LAUNCHER)" -c 'import sys; sys.exit(0 if sys.stdin.isatty() and sys.stdout.isatty() else 3)' || probe=$$?; \
		if [ "$$probe" = "3" ]; then \
			if [ "$(CONSENT_EXPLICIT)" = "1" ]; then \
				echo "✗ APPROVE_CLAUDE_CONSENT=1 needs operator proof: run from a terminal or pass BRIDGE_OPERATOR_TOKEN from bridge_consent.py issue-token" >&2; \
				exit 1; \
			fi; \
			echo "  – consent unchanged: needs operator terminal or BRIDGE_OPERATOR_TOKEN"; \
			exit 0; \
		fi; \
	fi; \
	$(call stage,Record explicit Claude transfer consent); \
	"$(BRIDGE_CONSENT_LAUNCHER)" "$(BRIDGE_CONSENT_SCRIPT)" grant --approve && \
	"$(BRIDGE_CONSENT_LAUNCHER)" "$(BRIDGE_CONSENT_SCRIPT)" check

## OpenCode plugin targets -----------------------------------------------------

OPENCODE_RIG_DIR := $(PROJECT_DIR)/plugins/opencode-rig
# `opencode plugin update` installs a fresh timestamped copy here; the newest copy is what a new
# session loads, so the verification reads it instead of the server's registry view.
OPENCODE_CACHE_DIR ?= $(HOME)/.cache/opencode

rig-install:
	@npm --prefix "$(OPENCODE_RIG_DIR)" install --no-audit --no-fund

rig-typecheck:
	@npm --prefix "$(OPENCODE_RIG_DIR)" run typecheck

rig-test:
	@npm --prefix "$(OPENCODE_RIG_DIR)" test

rig-format:
	@npm --prefix "$(OPENCODE_RIG_DIR)" run format

rig-pack:
	@npm --prefix "$(OPENCODE_RIG_DIR)" run pack:check

# Mirrors the package's CI gate: typecheck, formatting, Vitest suites, version sources,
# and the published tarball contract.
rig-check:
	@npm --prefix "$(OPENCODE_RIG_DIR)" run check

## Benchmark retention -------------------------------------------------------

# benchmarks/results/ is gitignored and nothing reclaims it, so every run accumulates.
# Deletions are unrecoverable; the bare target only reports, and -apply deletes.
# Override the window with DAYS=90.
DAYS ?= 30

prune-benchmarks:
	@python3 "$(PROJECT_DIR)/benchmarks/prune_results.py" --days $(DAYS)

prune-benchmarks-apply:
	@python3 "$(PROJECT_DIR)/benchmarks/prune_results.py" --days $(DAYS) --apply
