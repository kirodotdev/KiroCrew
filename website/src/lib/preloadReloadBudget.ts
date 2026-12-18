/**
 * The reload budget of main.tsx's stale-chunk recovery (`vite:preloadError`).
 *
 * A lazy chunk that fails to load reloads the tab, which fetches a fresh
 * index.html and chunk map. Two guards stop a chunk that is really missing from
 * reloading the tab forever: no reload within `RELOAD_COOLDOWN_MS` of the last
 * one, and at most `MAX_RELOADS` reloads in a row. Both live in sessionStorage,
 * so they survive the reload they guard.
 *
 * "In a row" ends when a load proves the last reload worked, which gives the
 * next stale-chunk event the whole budget again (index.html's boot reload count
 * resets the same way once a boot succeeds). A load proves it when either:
 * - it runs another build than the page that reloaded (the entry script URL
 *   differs): the reload picked up the new build it was for; or
 * - the chunk that failed has since arrived with a 2xx status, and the next
 *   failure is another chunk or comes in a later page. A chunk that arrives but
 *   whose own import is missing fails again, under its own URL, in the page it
 *   arrived in, before or after the arrival is seen; neither order is proof,
 *   so the count keeps rising.
 * A chunk that is really missing never gives either proof, so the count keeps
 * rising and stops at the cap.
 */

export const RELOADED_AT_KEY = 'vite-preload-reloaded-at'
export const RELOAD_COUNT_KEY = 'vite-preload-reload-count'
/** The page that last reloaded: its entry script, the chunk that failed, and
 *  the page in which that chunk later arrived with a 2xx (`proven`). */
export const RELOAD_FAILED_KEY = 'vite-preload-reload-failed'
export const RELOAD_COOLDOWN_MS = 10_000
export const MAX_RELOADS = 3

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>
/** Called inside a try: reading `sessionStorage` itself throws where storage is blocked. */
type GetStore = () => Store

/** The absolute URL of the chunk a preload error names, or '' when it names none (WebKit). */
export function failedChunkUrl(error: unknown, base: string): string {
  const message = error && typeof error === 'object' && 'message' in error ? (error as { message?: unknown }).message : undefined
  if (typeof message !== 'string') return ''
  const m = /(\S*\/assets\/[^\s'"]+\.(?:js|css))/.exec(message)
  if (!m) return ''
  try {
    return new URL(m[1], base).href
  } catch {
    return ''
  }
}

interface FailedRecord { entry?: unknown; chunk?: unknown; by?: unknown; proven?: unknown }

function readFailed(store: GetStore): FailedRecord | null {
  try {
    const raw = store().getItem(RELOAD_FAILED_KEY)
    const parsed: unknown = raw ? JSON.parse(raw) : null
    return parsed && typeof parsed === 'object' ? parsed as FailedRecord : null
  } catch {
    return null
  }
}

/**
 * Whether to reload for a stale-chunk error in page *page.id*. A yes is already
 * counted, with the page's entry script and the failed chunk kept for
 * `settleReloadBudget`. A count that cannot be written is a no: without it
 * nothing stops a loop.
 */
export function takeReload(store: GetStore, now: number, page: { entry: string | null; chunk: string; id: string }): boolean {
  let last = 0
  let count = 0
  try {
    last = Number(store().getItem(RELOADED_AT_KEY) || 0)
    count = Number(store().getItem(RELOAD_COUNT_KEY) || 0)
  } catch { /* storage blocked (privacy/partitioned) — treat as a first attempt */ }
  const failed = readFailed(store)
  const proven = failed && typeof failed.proven === 'string' ? failed.proven : ''
  // The last failed chunk arrived in some page; unless it is this page failing
  // on that same chunk again, the reload that brought it worked.
  if (proven && !(proven === page.id && failed?.chunk === page.chunk)) {
    count = 0
    // Saved before the record below drops the proof, so a cooldown return
    // still leaves the budget given back.
    try {
      store().setItem(RELOAD_COUNT_KEY, '0')
    } catch {
      return false
    }
  }
  // Every failure replaces the record, so a proof never outlives the failure
  // that followed it, and `by` keeps this page from proving its own failure.
  try {
    store().setItem(RELOAD_FAILED_KEY, JSON.stringify({ entry: page.entry ?? '', chunk: page.chunk, by: page.id }))
  } catch {
    return false
  }
  if (now - last < RELOAD_COOLDOWN_MS || count >= MAX_RELOADS) return false
  try {
    const s = store()
    s.setItem(RELOADED_AT_KEY, String(now))
    s.setItem(RELOAD_COUNT_KEY, String(count + 1))
    return true
  } catch {
    return false
  }
}

/**
 * At boot of page *page*: give the budget back when this page runs another
 * build than the one that reloaded, or else note this page as `proven` once the
 * failed chunk arrives with a 2xx (`watchChunkLoaded`); `takeReload` then judges
 * that proof at the next failure. The cooldown stamp is kept either way.
 */
export function settleReloadBudget(deps: {
  store: GetStore
  entry: string | null
  page: string
  watchChunkLoaded: (url: string, onLoaded: () => void) => void
}): void {
  const { store } = deps
  const failed = readFailed(store)
  if (!failed) return
  const { entry, chunk } = failed
  if (typeof entry === 'string' && entry && deps.entry && entry !== deps.entry) {
    try {
      const s = store()
      s.removeItem(RELOAD_COUNT_KEY)
      s.removeItem(RELOAD_FAILED_KEY)
    } catch { /* storage blocked: the cap stays, as before */ }
    return
  }
  if (typeof chunk !== 'string' || !chunk) return
  deps.watchChunkLoaded(chunk, () => {
    // Only the record this page started with, and never a failure of this page:
    // its chunk arrived but its import still failed (a missing import of its own).
    const now = readFailed(store)
    if (!now || now.chunk !== chunk || now.proven || now.by === deps.page) return
    try {
      store().setItem(RELOAD_FAILED_KEY, JSON.stringify({ ...now, proven: deps.page }))
    } catch { /* storage blocked: the cap stays, as before */ }
  })
}

/** `watchChunkLoaded` for the browser: Resource Timing's status of *url* in this page. */
export function watchChunkLoaded(url: string, onLoaded: () => void): void {
  if (typeof PerformanceObserver === 'undefined') return
  const ok = (e: PerformanceEntry) => {
    if (e.name !== url) return false
    // No status reported (WebKit, an opaque response) proves nothing.
    const status = (e as PerformanceResourceTiming).responseStatus
    return typeof status === 'number' && status >= 200 && status < 300
  }
  try {
    const observer = new PerformanceObserver((list) => {
      if (!list.getEntries().some(ok)) return
      observer.disconnect()
      onLoaded()
    })
    observer.observe({ type: 'resource', buffered: true })
  } catch { /* no Resource Timing: the cap stays, as before */ }
}

/** Whether *error* is a lazy chunk that failed to load (Chromium, Firefox, WebKit wording). */
export function isFailedChunkError(error: unknown): boolean {
  const message = error && typeof error === 'object' && 'message' in error ? (error as { message?: unknown }).message : undefined
  return typeof message === 'string' && /dynamically imported module|Importing a module script failed|Unable to preload CSS/.test(message)
}

/** The entry script this page runs (staleShellHeal.ts compares it with the served one). */
export function runningEntryScript(doc: Document = document): string | null {
  return doc.querySelector<HTMLScriptElement>('script[type="module"][src*="/assets/"]')?.src ?? null
}
