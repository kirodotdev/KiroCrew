/**
 * A lazy chunk's import whose next call, after a failed load, really fetches it
 * again.
 *
 * The browser keeps a failed `import()` in its module map, so calling the same
 * `import()` again fails at once with no new request: a Try Again after a lost
 * connection would never load the part. When the failure names the chunk's URL
 * (Chromium and Firefox do), the next call imports that URL with a fresh query,
 * which the module map does not know, so the browser fetches it. A failure that
 * names no URL (WebKit) keeps the plain import; Reload page is the way back there.
 *
 * shortcut: the fresh URL loads only the chunk itself; a chunk it imports that
 * also failed stays failed until a page reload. Upgrade if a part's own imports
 * turn out to fail on their own.
 */

const MODULE_URL_RE = /(?:https?:\/\/[^\s'"]+|\/[^\s'"]+)\.(?:m?js|tsx?|jsx)(?=$|[\s'"?#])/

/** The same-origin module URL a failed import's message names, else null. */
export function failedModuleUrl(error: unknown, base: string): string | null {
  const message = error && typeof error === 'object' && 'message' in error ? (error as { message?: unknown }).message : undefined
  if (typeof message !== 'string') return null
  const m = MODULE_URL_RE.exec(message)
  if (!m) return null
  try {
    const url = new URL(m[0], base)
    // Only ever a module of this dashboard's own origin.
    return url.origin === new URL(base).origin ? url.href : null
  } catch {
    return null
  }
}

export function freshChunkImport<M>(
  importChunk: () => Promise<M>,
  importUrl: (url: string) => Promise<M> = url => import(/* @vite-ignore */ url) as Promise<M>,
): () => Promise<M> {
  let failedUrl: string | null = null
  let attempt = 0
  const freshUrl = (url: string): string => {
    const fresh = new URL(url)
    fresh.searchParams.set('retry', String(++attempt))
    return fresh.href
  }
  return () => {
    const load = failedUrl ? importUrl(freshUrl(failedUrl)) : importChunk()
    return load.catch((e: unknown) => {
      failedUrl = failedModuleUrl(e, window.location.href) ?? failedUrl
      throw e
    })
  }
}
