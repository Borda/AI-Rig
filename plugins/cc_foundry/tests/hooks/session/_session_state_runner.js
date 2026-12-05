"use strict";
const fs = require("fs");
const os = require("os");
const vm = require("vm");
const path = require("path");
const child = require("child_process");
const { createRequire } = require("module");
const [hook, root, trackedJson, failGit, payloadJson] = process.argv.slice(2);
const requireHook = createRequire(hook);
const handlers = {};
const sentinel = path.join(root, "sentinel");
fs.mkdirSync(sentinel, { recursive: true });
const sandbox = {
  module: { exports: {} },
  require(name) {
    if (name === "os") return { ...os, tmpdir: () => sentinel };
    if (name === "child_process")
      return {
        execSync: child.execSync,
        execFileSync(command, args, options) {
          if (command !== "git" || args[0] !== "ls-files") throw new Error("Git unavailable");
          if (failGit === "real") return child.execFileSync(command, args, options);
          if (failGit !== "no") {
            const err = new Error("Git unavailable");
            if (failGit === "timeout") Object.assign(err, { status: 128, code: "ETIMEDOUT" });
            if (failGit === "overflow") Object.assign(err, { status: 128, code: "ENOBUFS" });
            throw err;
          }
          const pathspecs = args.slice(3);
          const artifactPaths = [
            "--",
            ".reports",
            ".experiments",
            ".developments",
            ".plans/blueprint",
            ".cache",
            ".temp",
          ];
          if (JSON.stringify(pathspecs) !== JSON.stringify(artifactPaths))
            throw new Error("Git inventory must be scoped to artifact roots");
          return JSON.parse(trackedJson).join("\0") + "\0";
        },
      };
    return requireHook(name);
  },
  Buffer,
  process: {
    platform: "win32",
    pid: process.pid,
    env: process.env,
    stderr: process.stderr,
    cwd: () => root,
    exit() {},
    stdin: {
      setEncoding() {},
      on(name, fn) {
        handlers[name] = fn;
      },
    },
  },
};
sandbox.require.main = sandbox.module;
vm.runInNewContext(fs.readFileSync(hook, "utf8"), sandbox, { filename: hook });
handlers.data(payloadJson || JSON.stringify({ hook_event_name: "SessionEnd", session_id: "cleanup-test" }));
handlers.end();
