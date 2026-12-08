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

  /** A page load of build *build*; `loaded` are the chunks that arrive with a 2xx. */
  function load(build: string, loaded: string[] = []) {
    // Each page load comes well after the cooldown of the last reload.
    now += 60_000
    vi.setSystemTime(now)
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
      'isSpeculativePublishPanelChunkError', 'isKatexChunkError', 'reloadKeepingSafe', 'settleReloadBudget', 'runningEntryScript',
      'failedChunkUrl', 'takeReload', 'watchChunkLoaded', code,
    )(
      win, sessionStorage, () => false, () => false, () => false, () => false, () => false,
      () => { reloaded = true; reloads += 1 }, settleReloadBudget, () => entry(build), failedChunkUrl, takeReload, watch,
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

  it('reloads again after a gateway restart once the failed chunk has loaded', async () => {
    const t = await tab()
    // Same build, the fetch failed while the gateway restarted; after the reload
    // the same chunk arrives, which proves the reload worked.
    expect(t.load('A').chunkFails('CrewEditorModal-x')).toBe(true)
    for (let i = 0; i < MAX_RELOADS; i++) {
      expect(t.load('A', [chunk('CrewEditorModal-x')]).chunkFails('CrewEditorModal-x')).toBe(true)
    }
    expect(t.reloads()).toBe(MAX_RELOADS + 1)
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
    expect(takeReload(blocked, 1_000_000, { entry: entry('A'), chunk: chunk('P') })).toBe(false)
  })

  it('keeps the count when the failed record is unreadable or names nothing', () => {
    const s = memory()
    s.m.set(RELOAD_COUNT_KEY, '3')
    s.m.set(RELOAD_FAILED_KEY, '{not json')
    settleReloadBudget({ store: s.get, entry: entry('B'), watchChunkLoaded: () => { throw new Error('not reached') } })
    expect(s.m.get(RELOAD_COUNT_KEY)).toBe('3')
    s.m.set(RELOAD_FAILED_KEY, JSON.stringify({ entry: '', chunk: '' }))
    settleReloadBudget({ store: s.get, entry: entry('B'), watchChunkLoaded: () => { throw new Error('not reached') } })
    expect(s.m.get(RELOAD_COUNT_KEY)).toBe('3')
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
