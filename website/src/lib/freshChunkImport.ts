/**
 * A lazy chunk's import whose next call, after a failed load, really fetches it
 * again.
 *
 * The browser keeps a failed `import()` in its module map, so calling the same
 * `import()` again fails at once with no new request: a Try Again after a lost
 * connection would never load the part. When the failure names the chunk's
 * production `/assets/` URL (Chromium and Firefox do), the next call imports
 * that URL with a fresh query, which the module map does not know, so the
 * browser fetches it. A failure that names no such URL (WebKit, or the dev
 * server's `/src/` modules) keeps the plain import; Reload page is the way back
 * there.
 *
 * The fresh URL loads only the chunk itself: a chunk it imports that also
 * failed stays failed in the module map. So when the fresh URL fails too, the
 * failure goes to main.tsx's `vite:preloadError` handler, as a failed Vite
 * import does, and takes its budgeted stale-chunk reload, which loads every
 * chunk again (lib/preloadReloadBudget.ts keeps that from looping).
 */

import { failedChunkUrl } from './preloadReloadBudget'

/** The same-origin `.js` chunk URL a failed import's message names, else null. */
function failedJsChunk(error: unknown): string | null {
  const href = failedChunkUrl(error, window.location.href)
  if (!href) return null
  const url = new URL(href)
  // Only ever a script chunk of this dashboard's own origin.
  return url.origin === window.location.origin && url.pathname.endsWith('.js') ? url.href : null
}

export function freshChunkImport<M>(
  importChunk: () => Promise<M>,
  importUrl: (url: string) => Promise<M> = url => import(/* @vite-ignore */ url) as Promise<M>,
): () => Promise<M> {
  let failedUrl: string | null = null
  let attempt = 0
  const freshUrl = (url: string): string => {
    const next = new URL(url)
    next.searchParams.set('retry', String(++attempt))
    return next.href
  }
  // A chunk loaded from a fresh URL is kept: the plain import would still fail.
  let fresh: Promise<M> | null = null
  return () => {
    if (fresh) return fresh
    const url = failedUrl
    const load = url ? importUrl(freshUrl(url)) : importChunk()
    if (url) fresh = load
    return load.catch((e: unknown) => {
      fresh = null
      // A retry that failed too: a chunk the part imports is still failed.
      if (url) window.dispatchEvent(Object.assign(new Event('vite:preloadError', { cancelable: true }), { payload: e }))
      failedUrl = failedJsChunk(e) ?? failedUrl
      throw e
    })
  }
}
