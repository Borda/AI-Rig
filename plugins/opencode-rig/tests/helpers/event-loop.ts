/**
 * Give the worker's event loop a full turn after every test.
 *
 * A Vitest worker reports progress to its runner and waits 60 s for the answer, which it can read only when the loop
 * turns. Tests that block on child processes and go on through resolved promises never let it, so a slow file fails the
 * run with `Timeout calling "onTaskUpdate"` although every test passed.
 */
import { afterEach } from "vitest"

// Kept from before any test installs fake timers.
const later = globalThis.setImmediate

// The second hop is queued from the loop's last phase, so timers and incoming messages are handled before it runs.
afterEach(() => new Promise<void>((resolve) => later(() => later(resolve))))
