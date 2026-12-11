/**
 * Loads the app-sdk registry (`window.__kirocrew_modules`) that every app bundle
 * needs before it runs. It is its own 501 KB chunk (126 KB gz) because it holds
 * every lucide icon (#18561), so the first load leaves it out.
 *
 * App entry points (rail rows, the pop-out button, app side-panel tabs,
 * session-control chips) start it on hover, focus or press, so the fetch is
 * mostly done by the click. No idle prefetch: a user who never opens an app
 * should not pay for it.
 */
import { speculativeChunkLoad } from '../lib/speculativeChunkLoad'

const registry = speculativeChunkLoad<unknown>(() => import('../app-sdk/shared-modules'), {
  chunk: /\/assets\/shared-modules-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('app registry chunk failed to load'),
})

/**
 * Start (or join) the registry load. Safe to call any number of times.
 * `demanded` is false for a load that must not reload the page when the chunk
 * is gone (a hover, a background startup mount); an app the user opens passes true.
 */
export function loadAppRegistry({ demanded = true }: { demanded?: boolean } = {}): Promise<unknown> {
  return registry.load({ demanded })
}

function prefetch() {
  loadAppRegistry({ demanded: false }).catch(() => {}) // the real open reports a failure
}

/** Spread onto an app entry point: hover, focus or press starts the load. */
export const appRegistryPrefetchHandlers = {
  onPointerEnter: prefetch,
  onFocus: prefetch,
  onPointerDown: prefetch,
}

/**
 * Whether a `vite:preloadError` is the registry chunk failing while only a hover
 * or a startup mount wanted it. main.tsx then skips its stale-chunk reload: a hover must not reload
 * the page over unsaved work. An app open that asks later fails on its own and
 * takes the normal reload path. Same rule as `isSpeculativeTerminalChunkError`.
 */
export const isSpeculativeAppRegistryChunkError = registry.isSpeculativeChunkError
