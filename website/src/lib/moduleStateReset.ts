/**
 * moduleStateReset — one list of every test reset for module state.
 *
 * A module that keeps state at module level (a cache, a queue, a latch) exports a
 * `__reset…ForTests` seam and registers it here when it loads. The vitest setup
 * (integration/setup.ts) runs every registered reset before each test, so state one
 * test leaves cannot reach the next test in the same file. Only modules a test file
 * actually loaded are on the list, so the setup imports this one module and not the
 * modules that own the state. `moduleStateReset.test.ts` fails when a seam in
 * `src/` is not registered.
 *
 * A production build registers nothing: the early return makes the call a no-op.
 */

const resets = new Set<() => void>()

/** Run `reset` before every test. Call it once at module level, next to the seam. */
export function registerModuleStateReset(reset: () => void): void {
  if (import.meta.env.PROD) return
  resets.add(reset)
}

/** Run every registered reset. The vitest setup calls this before each test. */
export function runModuleStateResets(): void {
  for (const reset of resets) reset()
}
