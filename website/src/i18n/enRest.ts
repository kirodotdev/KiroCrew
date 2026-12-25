/**
 * The English keys the first load does not name, loaded once, before any lazy component renders.
 *
 * A build keeps in the first load only the English keys its modules name, and
 * serves the rest as `virtual:kirocrew-en-rest` (scripts/lib/enCatalogSplit.mjs).
 * The same build wraps every lazy component factory under `src/` (outside
 * `src/i18n/`), and every other `import()` of code that names a left-out key,
 * in `withEnglishRest` / `withEnglishRestFactory`, so lazy code renders only
 * once these keys are registered: never a bare key, whatever language is
 * active, since English is every language's fallback.
 *
 * Outside a build the rest module is empty and nothing is wrapped.
 */

import { CATALOG_LOAD_TIMEOUT_MS, i18next, registerCatalogs, STRINGS_ADDED_EVENT } from './index'

let pending: Promise<void> | null = null
/**
 * True once a waiter was let go without the rest (a stall or a failed load), so
 * something may be on screen with bare keys. Module-level: the load that finally
 * succeeds may be a later retry, and it is the one that must repaint.
 */
let releasedWithoutRest = false

/**
 * Register the English rest. Concurrent and later calls share one load.
 *
 * Never rejects: a failed load is reported and dropped, so the next call tries
 * again, and the waiting page still renders (its strings from the rest show as
 * keys until a later load succeeds). A load that stalls releases its waiters
 * after `CATALOG_LOAD_TIMEOUT_MS`, the wait a language switch allows, and still
 * registers when it lands. Whichever load succeeds after a stall or a failure
 * repaints what was released meanwhile.
 */
export function loadEnglishRest(): Promise<void> {
  if (pending) return pending
  const load = import('virtual:kirocrew-en-rest').then(
    (mod) => {
      if (Object.keys(mod.default).length === 0) return
      registerCatalogs({ en: { translation: mod.default } })
      // Adding strings repaints nothing by itself (see STRINGS_ADDED_EVENT).
      if (releasedWithoutRest) {
        releasedWithoutRest = false
        i18next.emit(STRINGS_ADDED_EVENT)
      }
    },
    (err: unknown) => {
      pending = null
      releasedWithoutRest = true
      // eslint-disable-next-line no-console -- a failed chunk fetch must be visible
      console.error('i18n: loading the rest of the English catalog failed', err)
    },
  )
  let timer: ReturnType<typeof setTimeout> | undefined
  const stall = new Promise<void>((resolve) => {
    timer = setTimeout(() => { releasedWithoutRest = true; resolve() }, CATALOG_LOAD_TIMEOUT_MS)
  })
  pending = Promise.race([load.finally(() => clearTimeout(timer)), stall])
  return pending
}

/** Settle with `load` once the English rest is registered; a rejection of `load` passes through unchanged. */
export function withEnglishRest<T>(load: Promise<T>): Promise<T> {
  return Promise.all([load, loadEnglishRest()]).then(([mod]) => mod)
}

/** `factory`, whose every call settles only once the English rest is registered. */
export function withEnglishRestFactory<A extends unknown[], T>(factory: (...args: A) => Promise<T>): (...args: A) => Promise<T> {
  return (...args) => withEnglishRest(factory(...args))
}
