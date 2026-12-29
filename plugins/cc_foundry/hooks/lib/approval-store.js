// approval-store.js — the one module hooks ask about approval records.
//
// Every guard asks the store one question, `covers(action)`: does an unspent approval cover exactly this action? A
// spend answers it and consumes the token in the same step. The store owns:
//
//   * Record format: the backend scope table specifies the version each scope writes and its historical readers.
//     A `push-once` token is version 2 and carries the remote its question showed; a version-1 push token, written
//     before that field existed, is read by the historical reader, which takes the remote from the approving question.
//   * Scope binding: which fields an action must match exactly — command, remote, branch, HEAD, file digest, checkout
//     — built here from the action, never by the guard (`pushBinding`, `ghBinding`).
//   * Reservation, spend and revoke: one reservation per scope serializes writer, spenders and cleanup; a session's
//     cleanup removes only its own tokens (`revokeSession`).
//
// The record backend (`approval-grants.js`: record files, transcript proof, the writer and the self-grant guard) is
// loaded by this module alone. The store re-exports hook entry points at load time. Guards fail closed when the store
// cannot load and get a refusal reason if an approval check throws.

"use strict";

const path = require("path");

const backend = require(path.join(__dirname, "approval-grants.js"));

const LOCAL_GIT_SCOPE = "local-git-non-destructive";
const PUSH_SCOPE = "push-once";
const PUSH_RUN_SCOPE = "push-run";
// Single-use scopes whose pending tokens and spent claims a session's cleanup removes.
const SESSION_SCOPES = Object.freeze(backend.SCOPES.filter((row) => row.singleUse).map((row) => row.id));

/**
 * The fields a push must match exactly, per push scope.
 *
 * `push-once` binds the branch, HEAD and remote the push resolves to; `push-run` binds the branch and the remote word
 * the command spells, since a run's question shows `git push <remote> <branch>` literally.
 *
 * @param {{branch: string, head: string, remote: string|null, operand: string|undefined}} push The resolved push.
 * @returns {object} Scope id -> field -> exact value.
 */
function pushBinding({ branch, head, remote, operand }) {
  return {
    [PUSH_SCOPE]: { branch, head, remote },
    [PUSH_RUN_SCOPE]: { branch, remote: operand },
  };
}

/**
 * The fields a gh command must match exactly: the command text as run and the digest of every file it names now.
 *
 * Text the writer never records has no digest; `command` then mismatches first and names the real reason.
 *
 * @param {string} command The gh command, trimmed.
 * @param {string} cwd Session directory the file operands resolve from.
 * @returns {{command: string, files_sha256: string|null}}
 */
function ghBinding(command, cwd) {
  const files = backend.commandFileDigest(command, cwd);
  return { command, files_sha256: files.digest || null };
}

/**
 * Whether an unspent approval covers exactly this action; a single-use token that does is spent by this call.
 *
 * Kinds:
 *   * `grant` — the standing local Git grant (`cwd`): `{ok: true, line}` names the record line the rule prints.
 *   * `push` — one push (`cwd`, `callId`, `sessionId`, `transcriptPath`, `checkout`, and `push`: `cwd`, `branch`,
 *     `head`, `remote`, `operand`, `runProblem`). The exact `push-once` token is tried with the `push-run` token.
 *   * `gh` — one gh command (`scope`, `command`, `cwd`, `callId`, `sessionId`, `transcriptPath`).
 *
 * `sessionId` is the calling session: a single-use token is spent only by the session whose user approved it.
 *
 * Never throws: a failure refuses with its reason (fail closed).
 *
 * @param {object} action The action and the call that would run it.
 * @returns {{ok: true, line?: string}|{ok: false, reason: string}} Reasons never echo token values.
 */
function covers(action) {
  try {
    if (action?.kind === "grant") return backend.recordStatus(LOCAL_GIT_SCOPE, { cwd: action.cwd });
    if (action?.kind === "push") {
      const { push } = action;
      return backend.spendPushToken({
        cwd: action.cwd,
        callId: action.callId,
        sessionId: action.sessionId,
        checkout: action.checkout,
        transcriptPath: action.transcriptPath,
        push: {
          cwd: push.cwd,
          head: push.head,
          remote: push.remote,
          runProblem: push.runProblem,
          expected: pushBinding(push),
        },
      });
    }
    if (action?.kind === "gh") {
      const command = String(action.command).trim();
      return backend.spendToken(action.scope, {
        cwd: action.cwd,
        callId: action.callId,
        sessionId: action.sessionId,
        transcriptPath: action.transcriptPath,
        expected: ghBinding(command, action.cwd),
      });
    }
    return { ok: false, reason: "unknown approval action" };
  } catch (error) {
    return { ok: false, reason: `the approval could not be checked (${error.code || error.message})` };
  }
}

/**
 * Remove one session's pending tokens and spent claims of every single-use scope; best effort, never throws.
 *
 * Each scope is cleaned under its reservation, and only records whose `session_id` names this session go: a sibling
 * worktree session's live tokens stay.
 *
 * @param {{cwd?: string, sessionId?: string}} session Directory and session to clean.
 * @returns {void}
 */
function revokeSession({ cwd, sessionId }) {
  for (const scope of SESSION_SCOPES) {
    try {
      backend.removeRecord(scope, { cwd, sessionId });
    } catch (_) {
      // A held reservation or unreadable dir leaves that scope's tokens to expire.
    }
  }
}

module.exports = {
  LOCAL_GIT_SCOPE,
  PUSH_SCOPE,
  PUSH_RUN_SCOPE,
  SESSION_SCOPES,
  covers,
  ghBinding,
  pushBinding,
  revokeSession,
  // Checkout binding: where a push runs and which repository a session belongs to.
  DISCOVERY_ENV: backend.DISCOVERY_ENV,
  UNSAFE_DIRECTORY_WORD: backend.UNSAFE_DIRECTORY_WORD,
  checkoutRoot: backend.checkoutRoot,
  gitHead: backend.gitHead,
  siblingCheckout: backend.siblingCheckout,
  // The writer and the self-grant guard, run by the approval-guard hook.
  blockMessage: backend.blockMessage,
  recordAnswers: backend.recordAnswers,
  selfGrantProblem: backend.selfGrantProblem,
};
