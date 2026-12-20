/**
 * Evict the desktop shell's HTTP cache for the dashboard's own origin, before
 * a reload the page makes for itself onto a newer build.
 *
 * A page reload (`location.reload()`) reads the HTTP cache. Hashed assets are
 * cached `immutable`, so an entry the old build left there, with the headers it
 * was served with, is used again, and the desktop window can come back blank
 * until the user picks Force Reload, which ignores the cache. The page cannot
 * reload past the HTTP cache itself; only the shell's main process can evict
 * it. Two reloads ask for it: the stale-shell heal (staleShellHeal.ts) and the
 * reload on a new gateway version or bundle (hooks/websocket/bundleReload.ts).
 *
 * Returns null when no desktop bridge is present (a plain browser, a window on
 * a remote gateway, an older shell, tests), so a caller keeps its synchronous
 * path there. Otherwise never rejects: resolves false when no purge ran or the
 * shell did not answer within `timeoutMs`, since the reload goes ahead either
 * way.
 */

/** How long a reload waits for the shell's purge before it goes ahead. */
export const SHELL_CACHE_CLEAR_TIMEOUT_MS = 2_000

export function clearShellHttpCache(timeoutMs: number = SHELL_CACHE_CLEAR_TIMEOUT_MS): Promise<boolean> | null {
  const fn = typeof window !== 'undefined' ? window.electronAPI?.clearShellHttpCache : undefined
  if (typeof fn !== 'function') return null
  let purge: Promise<boolean>
  try {
    purge = Promise.resolve(fn()).then(
      v => v === true,
      () => false,
    )
  } catch {
    return Promise.resolve(false)
  }
  return new Promise<boolean>((resolve) => {
    const timer = setTimeout(() => resolve(false), timeoutMs)
    void purge.then((v) => {
      clearTimeout(timer)
      resolve(v)
    })
  })
}
