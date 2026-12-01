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
 * Two kinds of state need more than a reset that empties it:
 *
 * - A registry a composition root fills at module load (an edition's
 *   `extensions.tsx` calling `registerCapsuleSegment`, say) must keep those
 *   entries: emptying it would take the edition's configuration away before the
 *   first test. Register it with `registerModuleLoadStateReset`, which takes a
 *   snapshot on the first reset run, after every static import has loaded, and
 *   puts that snapshot back on each later run, dropping only what tests added.
 * - State a promise, timer or other callback writes when it settles can be
 *   written after the reset, by work a previous test started. Capture
 *   `testResetGeneration()` when the work starts and, once it has moved on, do
 *   nothing that follows the first await: no module write, no callback a caller
 *   chained on the result, no query invalidation or cache write, no event or
 *   banner, and no request still queued behind another (check before sending it,
 *   not after). A fence that covers only some of these is not a fence.
 *   `settleInThisTest(promise)` does this for everything chained on one promise.
 *
 * A production build registers nothing: the early return makes the call a no-op.
 * No reset ever runs there, so `testResetGeneration()` never moves and every check
 * on it passes.
 */

const resets = new Set<() => void>()
let generation = 0

/** Run `reset` before every test. Call it once at module level, next to the seam. */
export function registerModuleStateReset(reset: () => void): void {
  if (import.meta.env.PROD) return
  resets.add(reset)
}

/**
 * Put a module-load registry back to what it held after module load, before every
 * test. `capture` copies the state, `restore` replaces the state with a copy.
 * shortcut: the snapshot is taken on the first reset run after the call, so a module
 * a test body imports dynamically is snapshotted with whatever that test added to
 * it. Take the snapshot when the importing module finishes loading if that matters.
 */
export function registerModuleLoadStateReset<T>(capture: () => T, restore: (snapshot: T) => void): void {
  if (import.meta.env.PROD) return
  let atLoad: { snapshot: T } | null = null
  resets.add(() => {
    if (atLoad) restore(atLoad.snapshot)
    else atLoad = { snapshot: capture() }
  })
}

/** How many times the resets have run. Work started under one value is stale once it moves. */
export function testResetGeneration(): number {
  return generation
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
