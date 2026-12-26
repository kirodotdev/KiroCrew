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
 * A reset empties the state, but a request an earlier test started can still answer
 * after it and write into the next test's state. Wrap such a request in
 * `settleInThisTest` before anything is chained on it: an answer that arrives after a
 * reset never settles, so nothing chained on it runs.
 *
 * A production build registers nothing: the early return makes the call a no-op.
 * No reset ever runs there, so `settleInThisTest` hands the work back unchanged.
 */

const resets = new Set<() => void>()
let generation = 0

/** Run `reset` before every test. Call it once at module level, next to the seam. */
export function registerModuleStateReset(reset: () => void): void {
  if (import.meta.env.PROD) return
  resets.add(reset)
}

/**
 * `work`, settling only if no reset has run since this call. A stale settle never
 * arrives, so nothing a caller chained on the result runs in a later test.
 */
export function settleInThisTest<T>(work: Promise<T>): Promise<T> {
  if (import.meta.env.PROD) return work
  const startedIn = generation
  return new Promise<T>((resolve, reject) => {
    work.then(
      (value) => { if (startedIn === generation) resolve(value) },
      (error: unknown) => { if (startedIn === generation) reject(error) },
    )
  })
}

/** Run every registered reset. The vitest setup calls this before each test. */
export function runModuleStateResets(): void {
  generation++
  for (const reset of resets) reset()
}
