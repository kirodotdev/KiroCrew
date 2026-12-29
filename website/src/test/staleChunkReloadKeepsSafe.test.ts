import { readFileSync } from 'node:fs'
import path from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { transformWithOxc } from 'vite'

import { _resetSafeReloadForTests, captureSafeReload, reloadKeepingSafe } from '../lib/safeReload'
import { failedChunkUrl, takeReload } from '../lib/preloadReloadBudget'

// The stale-chunk recovery in main.tsx: a lazy import 404s after a rebuild and
// the tab reloads itself. On a crash-recovery load (`?safe=1`, #12907) that
// reload can fire during boot, before the user has picked a chat, and
// `captureSafeReload` has already stripped the flag -- so a bare
// `window.location.reload()` reopens the chat that crashed the renderer.
//
// main.tsx is the composition root and cannot be imported under test, so like
// bootFailureSurface.test.ts this runs the REAL handler sliced out of the
// source (type-stripped by vite's own transform) rather than grepping it: a
// reload that is present but unreachable still fails.

const MAIN_PATH = path.resolve(__dirname, '..', 'main.tsx')

/** The `vite:preloadError` listener registration, verbatim from main.tsx. */
function handlerSource(): string {
  const src = readFileSync(MAIN_PATH, 'utf8')
  const start = src.indexOf("window.addEventListener('vite:preloadError'")
  expect(start).toBeGreaterThan(-1)
  const end = src.indexOf('\n})', start)
  expect(end).toBeGreaterThan(start)
  return src.slice(start, end + 3)
}

/** Install the real handler against a fake window; return what it did. */
async function harness(opts: { safe: boolean; speculativeRegistry?: boolean; speculativePublishPanel?: boolean; speculativeNotificationSheet?: boolean; unprompted?: boolean; guideEngine?: boolean; katex?: boolean }) {
  const { code } = await transformWithOxc(handlerSource(), 'main-preload-handler.ts', { lang: 'ts' })
  const log: string[] = []
  const bootHref = `http://localhost:5476/?token=abc${opts.safe ? '&safe=1' : ''}`
  // The flag is captured (and stripped) at boot, before the handler can fire.
  captureSafeReload({
    location: { href: bootHref } as Location,
    history: { state: null, replaceState: () => {} } as unknown as History,
  })
  let listener: ((e: unknown) => void) | null = null
  const win = {
    addEventListener: (kind: string, fn: (e: unknown) => void) => {
      if (kind === 'vite:preloadError') listener = fn
    },
    location: {
      href: 'http://localhost:5476/?token=abc',
      reload: () => { log.push('reload') },
      replace: (url: string) => { log.push(`replace ${url}`) },
    },
  }
  const store = new Map<string, string>()
  const sessionStorage = {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => { store.set(k, v) },
  }
  new Function(
    'window', 'sessionStorage', 'isCatalogChunkError', 'isSpeculativeTerminalChunkError', 'isSpeculativeAppRegistryChunkError', 'isSpeculativePublishPanelChunkError', 'isSpeculativeNotificationSheetChunkError', 'isUnpromptedChunkError', 'isGuideEngineChunkError', 'isKatexChunkError', 'reloadKeepingSafe', 'runningEntryScript', 'failedChunkUrl', 'takeReload', 'preloadPageId', code,
  )(win, sessionStorage, () => false, () => false, () => !!opts.speculativeRegistry, () => !!opts.speculativePublishPanel, () => !!opts.speculativeNotificationSheet, () => !!opts.unprompted, () => !!opts.guideEngine, () => !!opts.katex, () => reloadKeepingSafe(win as unknown as Window), () => null, failedChunkUrl, takeReload, 'page-1')
  expect(listener).not.toBeNull()
  const preventDefault = vi.fn()
  listener!({ payload: new Error('Failed to fetch dynamically imported module'), preventDefault })
  return { log, preventDefault }
}

afterEach(() => _resetSafeReloadForTests())

describe('stale-chunk recovery reload (main.tsx vite:preloadError)', () => {
  it('keeps a crash-recovery load safe: reloads with safe=1 back in the address', async () => {
    const h = await harness({ safe: true })
    expect(h.preventDefault).toHaveBeenCalledTimes(1)
    expect(h.log).toEqual(['replace http://localhost:5476/?token=abc&safe=1'])
  })

  it('is a plain reload on a normal load', async () => {
    const h = await harness({ safe: false })
    expect(h.preventDefault).toHaveBeenCalledTimes(1)
    expect(h.log).toEqual(['reload'])
  })

  it('cancels a hover or startup app-registry failure without reloading', async () => {
    // Cancelled, or Vite rethrows it; not reloaded, or a hover drops unsaved work.
    const h = await harness({ safe: false, speculativeRegistry: true })
    expect(h.preventDefault).toHaveBeenCalledTimes(1)
    expect(h.log).toEqual([])
  })

  it('cancels a failed idle warm-up of the publish panel without reloading', async () => {
    // An unsent comment on the artifact page would not survive the reload.
    const h = await harness({ safe: false, speculativePublishPanel: true })
    expect(h.preventDefault).toHaveBeenCalledTimes(1)
    expect(h.log).toEqual([])
  })

  it('cancels a failed idle warm-up of the notification sheet without reloading', async () => {
    // The sheet was never opened; a draft on the page would not survive the reload.
    const h = await harness({ safe: false, speculativeNotificationSheet: true })
    expect(h.preventDefault).toHaveBeenCalledTimes(1)
    expect(h.log).toEqual([])
  })

  it('cancels a failed load of a part mounted unasked (computer-use view, composer app boxes) without reloading', async () => {
    // An agent's frame or a startup app mounted it while the person may be typing.
    const h = await harness({ safe: false, unprompted: true })
    expect(h.preventDefault).toHaveBeenCalledTimes(1)
    expect(h.log).toEqual([])
  })

  it('cancels a KaTeX chunk failure without reloading', async () => {
    // Math stays TeX source; a reload over a math message is not worth it.
    const h = await harness({ safe: false, katex: true })
    expect(h.preventDefault).toHaveBeenCalledTimes(1)
    expect(h.log).toEqual([])
  })

  it('leaves a guide engine chunk failure to its own notice: no reload, not cancelled', async () => {
    // The engine loads when a guide arrives, beside a possible unsent draft.
    const h = await harness({ safe: false, guideEngine: true })
    expect(h.preventDefault).not.toHaveBeenCalled()
    expect(h.log).toEqual([])
  })
})
