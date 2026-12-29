import { readFileSync } from 'node:fs'
import path from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { transformWithOxc } from 'vite'

import {
  MAX_RELOADS,
  RELOAD_COUNT_KEY,
  RELOAD_FAILED_KEY,
  failedChunkUrl,
  settleReloadBudget,
  takeReload,
  watchChunkLoaded,
} from '../lib/preloadReloadBudget'

// The reload budget of main.tsx's stale-chunk recovery, across page loads. Like
// staleChunkReloadKeepsSafe.test.ts this runs main.tsx's REAL boot code sliced
// out of the source (everything from after `captureSafeReload()` to the end of
// the `vite:preloadError` listener), once per simulated page load, over one
// sessionStorage that survives the reloads the way the browser's does.

const MAIN_PATH = path.resolve(__dirname, '..', 'main.tsx')
const ORIGIN = 'http://localhost:5476'
const chunk = (name: string) => `${ORIGIN}/assets/${name}.js`
const entry = (build: string) => `${ORIGIN}/assets/main-${build}.js`

function bootSource(): string {
  const src = readFileSync(MAIN_PATH, 'utf8')
  const marker = 'captureSafeReload()\n'
  const start = src.indexOf(marker)
  expect(start).toBeGreaterThan(-1)
  const listener = src.indexOf("window.addEventListener('vite:preloadError'", start)
  expect(listener).toBeGreaterThan(start)
  const end = src.indexOf('\n})', listener)
  expect(end).toBeGreaterThan(listener)
  return src.slice(start + marker.length, end + 3)
}

/** One tab: a sessionStorage that lives across its page loads, and a clock. */
async function tab() {
  const { code } = await transformWithOxc(bootSource(), 'main-boot.ts', { lang: 'ts' })
  const store = new Map<string, string>()
  const sessionStorage = {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => { store.set(k, v) },
    removeItem: (k: string) => { store.delete(k) },
  }
  let now = Date.UTC(2026, 11, 8, 9, 0, 0)
  let reloads = 0
  let pages = 0

  /** A page load of build *build*; `loaded` are the chunks that arrive with a 2xx. */
  function load(build: string, loaded: string[] = []) {
    // Each page load comes well after the cooldown of the last reload.
    now += 60_000
    vi.setSystemTime(now)
    pages += 1
    let listener: ((e: unknown) => void) | null = null
    let reloaded = false
    const win = {
      addEventListener: (kind: string, fn: (e: unknown) => void) => { if (kind === 'vite:preloadError') listener = fn },
      location: { href: `${ORIGIN}/members` },
    }
    // The real decision code; the page's own facts (its entry script, what
    // Resource Timing saw) are this page's.
    const watch = (url: string, onLoaded: () => void) => { if (loaded.includes(url)) onLoaded() }
    new Function(
      'window', 'sessionStorage', 'isCatalogChunkError', 'isSpeculativeTerminalChunkError', 'isSpeculativeAppRegistryChunkError',
      'isSpeculativePublishPanelChunkError', 'isSpeculativeNotificationSheetChunkError', 'isUnpromptedChunkError', 'isGuideEngineChunkError', 'isKatexChunkError', 'reloadKeepingSafe', 'settleReloadBudget', 'runningEntryScript',
      'failedChunkUrl', 'takeReload', 'watchChunkLoaded', 'performance', code,
    )(
      win, sessionStorage, () => false, () => false, () => false, () => false, () => false, () => false, () => false, () => false,
      () => { reloaded = true; reloads += 1 }, settleReloadBudget, () => entry(build), failedChunkUrl, takeReload, watch,
      { timeOrigin: 1_000 * pages },
    )
    expect(listener).not.toBeNull()
    return {
      /** A lazy chunk fails to load; whether the page reloaded for it. */
      chunkFails(name: string): boolean {
        listener!({ payload: new Error(`Failed to fetch dynamically imported module: ${chunk(name)}`), preventDefault: () => {} })
        return reloaded
      },
    }
  }
  return { load, store, reloads: () => reloads }
}

afterEach(() => { vi.useRealTimers() })

describe('stale-chunk reload budget across page loads (main.tsx)', () => {
  it('reloads for a 4th stale chunk after three that a reload fixed', async () => {
    const t = await tab()
    // Three deploys while the tab stays open: each time a chunk of the old build
    // is gone, the reload lands on the new build, which then works.
    expect(t.load('A').chunkFails('Members-a1')).toBe(true)
    expect(t.load('B').chunkFails('Members-b1')).toBe(true)
    expect(t.load('C').chunkFails('Members-c1')).toBe(true)
    expect(t.load('D').chunkFails('Members-d1')).toBe(true)
    expect(t.reloads()).toBe(4)
  })

  it('reloads again after gateway restarts once each failed chunk has loaded', async () => {
    const t = await tab()
    // Same build each time: the fetch failed while the gateway restarted. The
    // reloaded page loads the chunk, so the next failure gets the whole budget.
    expect(t.load('A').chunkFails('CrewEditorModal-x')).toBe(true)
    // A later failure of another chunk in the page where it arrived.
    expect(t.load('A', [chunk('CrewEditorModal-x')]).chunkFails('Schedule-y')).toBe(true)
    // The failed chunk arrives; the same chunk fails again in a later page.
    t.load('A', [chunk('Schedule-y')])
    expect(t.load('A').chunkFails('Schedule-y')).toBe(true)
    t.load('A', [chunk('Schedule-y')])
    expect(t.load('A').chunkFails('Members-z')).toBe(true)
    expect(t.reloads()).toBe(MAX_RELOADS + 1)
  })

  it('stops when the failed chunk arrives but fails again in the same page (its own import is missing)', async () => {
    const t = await tab()
    expect(t.load('A').chunkFails('Page-p')).toBe(true)
    expect(t.load('A', [chunk('Page-p')]).chunkFails('Page-p')).toBe(true)
    expect(t.load('A', [chunk('Page-p')]).chunkFails('Page-p')).toBe(true)
    expect(t.load('A', [chunk('Page-p')]).chunkFails('Page-p')).toBe(false)
    expect(t.reloads()).toBe(MAX_RELOADS)
  })

  it('stops after three reloads when the same chunk keeps failing on the same build', async () => {
    const t = await tab()
    expect(t.load('A').chunkFails('Missing-1')).toBe(true)
    expect(t.load('A').chunkFails('Missing-1')).toBe(true)
    expect(t.load('A').chunkFails('Missing-1')).toBe(true)
    expect(t.load('A').chunkFails('Missing-1')).toBe(false)
    expect(t.reloads()).toBe(MAX_RELOADS)
  })

  it('stops when two missing chunks take turns failing', async () => {
    const t = await tab()
    const results = ['X', 'Y', 'X', 'Y'].map(n => t.load('A').chunkFails(`Missing-${n}`))
    expect(results).toEqual([true, true, true, false])
  })

  it('does not count a chunk that some other page load fetched as proof', async () => {
    const t = await tab()
    expect(t.load('A').chunkFails('Missing-1')).toBe(true)
    // Other chunks load fine; the failed one never does.
    expect(t.load('A', [chunk('Other')]).chunkFails('Missing-1')).toBe(true)
    expect(t.load('A', [chunk('Other')]).chunkFails('Missing-1')).toBe(true)
    expect(t.load('A', [chunk('Other')]).chunkFails('Missing-1')).toBe(false)
  })
})

describe('preloadReloadBudget', () => {
  const memory = () => {
    const m = new Map<string, string>()
    return { m, get: () => ({ getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v) }, removeItem: (k: string) => { m.delete(k) } }) }
  }

  it('reads the chunk URL from Chromium, Firefox and CSS preload messages, and none from WebKit', () => {
    expect(failedChunkUrl(new Error(`Failed to fetch dynamically imported module: ${chunk('P-1')}`), ORIGIN)).toBe(chunk('P-1'))
    expect(failedChunkUrl(new Error(`error loading dynamically imported module: ${chunk('P-2')}`), ORIGIN)).toBe(chunk('P-2'))
    expect(failedChunkUrl(new Error('Unable to preload CSS for /assets/P-3.css'), `${ORIGIN}/x`)).toBe(`${ORIGIN}/assets/P-3.css`)
    expect(failedChunkUrl(new Error('Importing a module script failed.'), ORIGIN)).toBe('')
    expect(failedChunkUrl('not an error', ORIGIN)).toBe('')
  })

  it('does not reload when storage is blocked', () => {
    const blocked = () => { throw new Error('SecurityError') }
    expect(takeReload(blocked, 1_000_000, { entry: entry('A'), chunk: chunk('P'), id: 'p' })).toBe(false)
  })

  it('keeps the count when the failed record is unreadable or names nothing', () => {
    const s = memory()
    s.m.set(RELOAD_COUNT_KEY, '3')
    s.m.set(RELOAD_FAILED_KEY, '{not json')
    settleReloadBudget({ store: s.get, entry: entry('B'), page: 'p', watchChunkLoaded: () => { throw new Error('not reached') } })
    expect(s.m.get(RELOAD_COUNT_KEY)).toBe('3')
    s.m.set(RELOAD_FAILED_KEY, JSON.stringify({ entry: '', chunk: '' }))
    settleReloadBudget({ store: s.get, entry: entry('B'), page: 'p', watchChunkLoaded: () => { throw new Error('not reached') } })
    expect(s.m.get(RELOAD_COUNT_KEY)).toBe('3')
  })

  it('ignores a proof that arrives after a later failure replaced the record', () => {
    const s = memory()
    expect(takeReload(s.get, 100_000, { entry: entry('A'), chunk: chunk('P'), id: 'p1' })).toBe(true)
    let late: (() => void) | null = null
    settleReloadBudget({ store: s.get, entry: entry('A'), page: 'p2', watchChunkLoaded: (_url, onLoaded) => { late = onLoaded } })
    expect(takeReload(s.get, 200_000, { entry: entry('A'), chunk: chunk('Q'), id: 'p2' })).toBe(true)
    late!()
    expect(JSON.parse(s.m.get(RELOAD_FAILED_KEY)!)).toEqual({ entry: entry('A'), chunk: chunk('Q'), by: 'p2' })
    expect(s.m.get(RELOAD_COUNT_KEY)).toBe('2')
  })

  it('does not take a chunk that fails in a page, and arrives after, as proof for a later page', () => {
    // Its own import is missing, and the page saw the failure before the arrival.
    const s = memory()
    expect(takeReload(s.get, 100_000, { entry: entry('A'), chunk: chunk('P'), id: 'p1' })).toBe(true)
    let arrived: (() => void) | null = null
    settleReloadBudget({ store: s.get, entry: entry('A'), page: 'p2', watchChunkLoaded: (_url, onLoaded) => { arrived = onLoaded } })
    expect(takeReload(s.get, 200_000, { entry: entry('A'), chunk: chunk('P'), id: 'p2' })).toBe(true)
    arrived!()
    settleReloadBudget({ store: s.get, entry: entry('A'), page: 'p3', watchChunkLoaded: () => {} })
    expect(takeReload(s.get, 300_000, { entry: entry('A'), chunk: chunk('P'), id: 'p3' })).toBe(true)
    expect(takeReload(s.get, 400_000, { entry: entry('A'), chunk: chunk('P'), id: 'p4' })).toBe(false)
  })

  it('drops a proof when the proving page then fails on that chunk inside the cooldown', () => {
    const s = memory()
    expect(takeReload(s.get, 100_000, { entry: entry('A'), chunk: chunk('P'), id: 'p1' })).toBe(true)
    // p2 is the reload: P arrives (proof), then P fails again 2 s after p1's reload.
    settleReloadBudget({ store: s.get, entry: entry('A'), page: 'p2', watchChunkLoaded: (_url, onLoaded) => onLoaded() })
    expect(takeReload(s.get, 102_000, { entry: entry('A'), chunk: chunk('P'), id: 'p2' })).toBe(false)
    // A later page failing on P is not helped by p2's proof.
    settleReloadBudget({ store: s.get, entry: entry('A'), page: 'p3', watchChunkLoaded: () => {} })
    expect(takeReload(s.get, 200_000, { entry: entry('A'), chunk: chunk('P'), id: 'p3' })).toBe(true)
    expect(s.m.get(RELOAD_COUNT_KEY)).toBe('2')
  })

  it('keeps a proof given back when another chunk fails inside the cooldown', () => {
    const s = memory()
    s.m.set(RELOAD_COUNT_KEY, '2')
    expect(takeReload(s.get, 100_000, { entry: entry('A'), chunk: chunk('P'), id: 'p1' })).toBe(true)
    expect(s.m.get(RELOAD_COUNT_KEY)).toBe('3')
    // p2 is the reload: P arrives (proof), then Q fails 2 s after p1's reload.
    settleReloadBudget({ store: s.get, entry: entry('A'), page: 'p2', watchChunkLoaded: (_url, onLoaded) => onLoaded() })
    expect(takeReload(s.get, 102_000, { entry: entry('A'), chunk: chunk('Q'), id: 'p2' })).toBe(false)
    expect(s.m.get(RELOAD_COUNT_KEY)).toBe('0')
    // Past the cooldown, the next failure still reloads.
    expect(takeReload(s.get, 200_000, { entry: entry('A'), chunk: chunk('R'), id: 'p2' })).toBe(true)
  })

  it('takes only a 2xx Resource Timing entry for the exact chunk as proof', () => {
    let callback: ((list: { getEntries: () => unknown[] }) => void) | null = null
    const disconnect = vi.fn()
    class FakeObserver {
      constructor(cb: (list: { getEntries: () => unknown[] }) => void) { callback = cb }
      observe(opts: unknown) { expect(opts).toEqual({ type: 'resource', buffered: true }) }
      disconnect = disconnect
    }
    vi.stubGlobal('PerformanceObserver', FakeObserver)
    try {
      const onLoaded = vi.fn()
      watchChunkLoaded(chunk('P'), onLoaded)
      const fire = (entries: unknown[]) => callback!({ getEntries: () => entries })
      fire([{ name: chunk('P'), responseStatus: 404 }])
      fire([{ name: chunk('P') }]) // WebKit reports no status
      fire([{ name: chunk('Other'), responseStatus: 200 }])
      expect(onLoaded).not.toHaveBeenCalled()
      fire([{ name: chunk('P'), responseStatus: 200 }])
      expect(onLoaded).toHaveBeenCalledTimes(1)
      expect(disconnect).toHaveBeenCalledTimes(1)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
