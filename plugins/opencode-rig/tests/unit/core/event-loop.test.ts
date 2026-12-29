/** The event loop turns between tests, so a long file of blocking tests can still hear from its runner. */
import { describe, expect, it } from "vitest"

describe("event loop between tests", () => {
  let fired = false

  it("leaves a due timer behind and keeps the loop busy", () => {
    setTimeout(() => {
      fired = true
    }, 0)
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 5)
  })

  it("finds that the timer has run before the next test", () => {
    expect(fired).toBe(true)
  })
})
