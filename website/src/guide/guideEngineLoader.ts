/**
 * The guide engine (`guideEngine.ts`), loaded once, on demand.
 *
 * GuideProvider asks for it as soon as the pending-guides read holds a guide,
 * and a guide link asks for it when pressed. Until it lands no guide is shown,
 * which is what a guide already does until the pending-guides read answers.
 */
import { useEffect, useState, useSyncExternalStore } from 'react'

/** How long a failed load waits before the next try. */
const RETRY_MS = 5_000

export type GuideEngine = typeof import('./guideEngine')

let engine: GuideEngine | null = null
let pending: Promise<GuideEngine> | null = null
let loadError: Error | null = null
const listeners = new Set<() => void>()

/** Load the engine. Concurrent and later calls share one load; a failed load
 *  is dropped, so the next call tries again. */
export function loadGuideEngine(): Promise<GuideEngine> {
  if (engine) return Promise.resolve(engine)
  if (!pending) {
    pending = import('./guideEngine').then(
      (mod) => {
        engine = mod
        loadError = null
        for (const l of listeners) l()
        return mod
      },
      (err: unknown) => {
        pending = null
        loadError = err instanceof Error ? err : new Error(String(err))
        for (const l of listeners) l()
        throw err
      },
    )
  }
  return pending
}

/** The engine's chunks: `guideEngine` and the modules it re-exports. */
const GUIDE_ENGINE_CHUNK_RE = /\/assets\/(?:guideEngine|guideActions|findByName|guideLinks)-[\w-]+\.js\b/

/**
 * Whether a `vite:preloadError` is the guide engine's chunk failing. main.tsx
 * then skips its page reload: the engine loads when a guide arrives, not on a
 * press, so a reload there could drop an unsent draft. The load sees the
 * failure itself, shows its notice and retries. An error that names no URL
 * (WebKit) keeps the normal reload path.
 */
export function isGuideEngineChunkError(error: unknown): boolean {
  const message = error && typeof error === 'object' && 'message' in error ? (error as { message?: unknown }).message : undefined
  return typeof message === 'string' && GUIDE_ENGINE_CHUNK_RE.test(message)
}

/** The engine when it has loaded, else null. */
export function loadedGuideEngine(): GuideEngine | null {
  return engine
}

function subscribe(onChange: () => void): () => void {
  listeners.add(onChange)
  return () => { listeners.delete(onChange) }
}

/** The last load failure stays visible until a retry succeeds. */
export function useGuideEngineError(): Error | null {
  return useSyncExternalStore(subscribe, () => loadError, () => loadError)
}

/** The engine, re-rendering when it lands; starts the load while `wanted`. */
export function useGuideEngine(wanted: boolean): GuideEngine | null {
  const loaded = useSyncExternalStore(subscribe, loadedGuideEngine, loadedGuideEngine)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (!wanted || loaded) return
    let live = true
    let timer: ReturnType<typeof setTimeout> | undefined
    loadGuideEngine().catch((err: unknown) => {
      // eslint-disable-next-line no-console -- a failed chunk fetch must be visible
      console.error('guide: loading the guide engine failed', err)
      if (live) timer = setTimeout(() => setAttempt(n => n + 1), RETRY_MS)
    })
    return () => { live = false; clearTimeout(timer) }
  }, [wanted, loaded, attempt])
  return loaded
}
