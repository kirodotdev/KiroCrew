/**
 * One lazily loaded chunk that a speculative load (a hover, a startup mount, an
 * idle warm-up) may start before anyone needs it, and whose failure while only
 * that load wanted it must not reload the page: main.tsx asks
 * `isSpeculativeChunkError` before its stale-chunk reload. A load that someone
 * needs (`demanded`, the default) keeps the normal reload path.
 */
export interface SpeculativeChunkLoad<M> {
  /** Start (or join) the load. Safe to call any number of times. */
  load(opts?: { demanded?: boolean }): Promise<M>
  /** Whether a `vite:preloadError` is this chunk failing while only a speculative load wanted it. */
  isSpeculativeChunkError(error: unknown): boolean
}

export function speculativeChunkLoad<M>(
  importChunk: () => Promise<M>,
  { chunk, loadError }: { chunk: RegExp; loadError: () => Error },
): SpeculativeChunkLoad<M> {
  let loaded: Promise<M> | null = null
  /** The load still in flight: who is waiting on it, or null once it settled. */
  let inFlight: { demanded: boolean } | null = null
  /** The preload error main.tsx cancelled for the load in flight, which then resolves to undefined. */
  let cancelled: unknown = null

  function start(): Promise<M> {
    if (!loaded) {
      // Marked before the import, and the handlers are chained on a separate
      // statement: chained on `import()` itself, Vite's build puts them inside its
      // preload wrapper, so they ran (and cleared the mark) before the wrapper
      // fired `vite:preloadError`, and main.tsx then reloaded the page.
      const load = { demanded: false }
      inFlight = load
      cancelled = null
      const p = importChunk()
      const settle = () => { if (inFlight === load) inFlight = null }
      loaded = p.then(
        m => {
          settle()
          // main.tsx cancels the preload error of a speculative load; Vite then
          // resolves to undefined instead of rejecting. The cancelled error names
          // the failed chunk, so a retry (freshChunkImport) can fetch it again.
          if (!m) throw cancelled ?? loadError()
          return m
        },
        (e: unknown) => { settle(); throw e },
      ).catch((e: unknown) => {
        // A failed fetch (offline, a redeploy dropped the chunk): forget it so the
        // next call imports again. The browser keeps the failed import in its
        // module map, though, so that call fails at once with no new request; the
        // next demanded load then takes main.tsx's one reload, which loads it.
        loaded = null
        throw e
      })
    }
    return loaded
  }

  return {
    load({ demanded = true } = {}) {
      const p = start()
      if (demanded && inFlight) inFlight.demanded = true
      return p
    },
    isSpeculativeChunkError(error) {
      if (!inFlight || inFlight.demanded) return false
      const message = error && typeof error === 'object' && 'message' in error ? (error as { message?: unknown }).message : undefined
      if (typeof message !== 'string') return false
      // WebKit names no URL; in this window the speculative load is the likely source.
      if (/\/assets\//.test(message) && !chunk.test(message)) return false
      cancelled = error
      return true
    },
  }
}
