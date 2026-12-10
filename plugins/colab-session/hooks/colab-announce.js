#!/usr/bin/env node
// SubagentStart: tell a spawned agent how to reach a GPU or TPU through this plugin.
//
// The main conversation sees the `run` skill's description in every session. A subagent may not, and many have no
// Skill tool, so this note gives it the helper path and the handoff file. It adds context only: it never blocks,
// allocates or runs anything. COLAB_AUTO=off silences it, as it silences every automatic Colab route.

"use strict";

const path = require("path");

const root = path.resolve(__dirname, "..");

function note() {
  const helper = path.join(root, "bin", "colab_run.py");
  const handoff = path.join(root, "references", "perf-profiling.md");
  return [
    "colab-session plugin: a task that needs a CUDA GPU or a TPU this machine lacks (Apple MPS and ROCm do not count)",
    "can run on Google Colab. Never ask, allocate or release yourself, and never call the `colab` CLI: read",
    `${handoff} and follow its Agent section; the helper is \`python -I "${helper}"\`.`,
    "Skip all of this when your prompt says the lead measures on Colab.",
  ].join(" ");
}

if ((process.env.COLAB_AUTO || "").trim().toLowerCase() !== "off") {
  process.stdout.write(
    JSON.stringify({
      hookSpecificOutput: { hookEventName: "SubagentStart", additionalContext: note() },
    }),
  );
}
