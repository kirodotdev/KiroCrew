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
 * - the chunk that failed has since arrived with a 2xx status in this page.
 * A chunk that is really missing does neither: its build is unchanged and it
 * keeps answering an error, so the count keeps rising and stops at the cap.
 */

export const RELOADED_AT_KEY = 'vite-preload-reloaded-at'
export const RELOAD_COUNT_KEY = 'vite-preload-reload-count'
/** The page that last reloaded: its entry script and the chunk that failed. */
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

/**
 * Whether to reload for a stale-chunk error. A yes is already counted, with the
 * page's entry script and the failed chunk kept for `settleReloadBudget`. A
 * count that cannot be written is a no: without it nothing stops a loop.
 */
export function takeReload(store: GetStore, now: number, page: { entry: string | null; chunk: string }): boolean {
  let last = 0
  let count = 0
  try {
    last = Number(store().getItem(RELOADED_AT_KEY) || 0)
    count = Number(store().getItem(RELOAD_COUNT_KEY) || 0)
  } catch { /* storage blocked (privacy/partitioned) — treat as a first attempt */ }
  if (now - last < RELOAD_COOLDOWN_MS || count >= MAX_RELOADS) return false
  try {
    const s = store()
    s.setItem(RELOADED_AT_KEY, String(now))
    s.setItem(RELOAD_COUNT_KEY, String(count + 1))
    s.setItem(RELOAD_FAILED_KEY, JSON.stringify({ entry: page.entry ?? '', chunk: page.chunk }))
    return true
  } catch {
    return false
  }
}

/**
 * At boot: give the budget back once this load proves the last reload worked
 * (see the module doc). `watchChunkLoaded` calls back when the chunk arrives
 * with a 2xx status; the cooldown stamp is kept either way.
 */
export function settleReloadBudget(deps: {
  store: GetStore
  entry: string | null
  watchChunkLoaded: (url: string, onLoaded: () => void) => void
}): void {
  const { store } = deps
  let failed: { entry?: unknown; chunk?: unknown } | null = null
  try {
    const raw = store().getItem(RELOAD_FAILED_KEY)
    failed = raw ? JSON.parse(raw) : null
  } catch {
    return
  }
  if (!failed || typeof failed !== 'object') return
  const reset = () => {
    try {
      const s = store()
      s.removeItem(RELOAD_COUNT_KEY)
      s.removeItem(RELOAD_FAILED_KEY)
    } catch { /* storage blocked: the cap stays, as before */ }
  }
  const { entry, chunk } = failed
  if (typeof entry === 'string' && entry && deps.entry && entry !== deps.entry) {
    reset()
    return
  }
  if (typeof chunk === 'string' && chunk) deps.watchChunkLoaded(chunk, reset)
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
