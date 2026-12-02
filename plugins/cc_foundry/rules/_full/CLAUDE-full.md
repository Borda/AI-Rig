## CLAUDE.src.md — worked detail

Full detail behind the `CLAUDE.src.md` stub (`~/.claude/CLAUDE.md` post-install). The rule itself stays in the stub, always loaded — this file is illustration only, fetched at the trigger point named in the stub section.

### Subagent Strategy — subagent_type telemetry

Telemetry shows `general-purpose` gets picked *despite* the spawn prompt's own lead line naming the correct specialist (e.g. prompt says "foundry:sw-engineer — convert X to jsonargparse", dispatch says `general-purpose` anyway). Likely cause: misreading "Agent Teams: user-invoked only" as covering *any* named specialist rather than only the formal multi-agent Team protocol. §Agent Teams is a separate, narrower gate (model tiering + TEAM_PROTOCOL.md + AgentSpeak v2, user-invoked only) — it does NOT restrict picking a specialist for an ordinary single-agent spawn, ad-hoc or background included. Separately: omitting `subagent_type` also defaults to `general-purpose` (tool-level fallback), skips agent-tracking writes, making the spawn invisible in the 🤖 status segment from dispatch.

### Reuse inventory — before any code is written

Applies to every actor that writes code: the main session, a subagent, or a delegate (Codex, OpenCode) reached through a bridge. Run it before the first edit, not after the draft.

1. **Scan in order**: existing project code and patterns → standard library or native platform → already-declared dependencies (manifest, lockfile, `help(pkg)`, the package's docs or source). Enumerate what each dependency exposes; a missed built-in is a design smell even when the new code is correct.
2. **Compose, don't write**: when the pieces exist, build the requested behaviour from them. Extend or subclass before duplicating; a new helper that mirrors an existing one is the same error.
3. **Record the result** in the plan or handoff as one line: what was found and reused, or what was checked and found missing. A delegated brief carries this inventory (`bridge:implement` brief item "reuse inventory").
4. **Exceptions — own implementation is allowed when**: the goal is the implementation itself (learning, a library whose job is that feature); it drops a heavy dependency; measured performance beats what the existing building block delivers; or nothing fits. A new dependency for what an existing one already covers counts as the same error.

Example: a demo needs image resizing and drawing boxes. The manifest already lists an imaging library and a vision toolkit whose helpers cover both; the plan records "resize and box drawing: reuse the declared helpers; no custom code". Hand-written resize or annotation code, or a second imaging dependency, fails the inventory.
