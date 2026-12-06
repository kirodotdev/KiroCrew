/**
 * A tab booted from the service worker's cached shell while the gateway
 * restarts onto a new build must break out of that shell once the gateway
 * answers again.
 *
 * The cached shell is the OLD build's. The boot probe (`installStaleShellHeal`)
 * runs once, 3 s after boot. While the gateway is down the worker answers the
 * probe's own `/index.html` fetch from the same cache (`sw.js` networkFirstShell:
 * a failed non-navigation GET falls to `caches.match`), so the probe reads
 * "fresh". Without a worker the fetch rejects and the probe skips. Either way
 * the first `dashboard` status frame then becomes the version baseline, so
 * `useBundleReload` never sees a change and the tab keeps the old code against
 * the new gateway.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'

import { HEAL_PROBE_DELAY_MS, installStaleShellHeal } from '../../lib/staleShellHeal'
import { _resetSafeReloadForTests } from '../../lib/safeReload'
import { useBundleReload } from './bundleReload'
import type { StatusData } from '../../types'

const SHELL = (entry: string) => `<html><head><script type="module" src="${entry}"></script></head></html>`
const STAMP_KEY = 'kc-stale-shell-heal-at'

function frame(over: Record<string, unknown> = {}): StatusData {
  return { version: '0.16.0', bundle_id: 'new-bundle', sessions: 1, ...over } as unknown as StatusData
}

describe('a tab booted from the cached shell while the gateway was down', () => {
  const origLocation = window.location
  const origServiceWorker = Object.getOwnPropertyDescriptor(window.navigator, 'serviceWorker')
  const origCaches = Object.getOwnPropertyDescriptor(window, 'caches')
  let reload: ReturnType<typeof vi.fn>
  let unregister: ReturnType<typeof vi.fn>
  let gateway: { up: boolean; entry: string; worker: boolean }
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
    window.sessionStorage.clear()
    reload = vi.fn()
    unregister = vi.fn().mockResolvedValue(true)
    Object.defineProperty(window.navigator, 'serviceWorker', {
      configurable: true,
      value: { getRegistrations: vi.fn().mockResolvedValue([{ unregister }]) },
    })
    Object.defineProperty(window, 'caches', {
      configurable: true,
      value: { keys: vi.fn().mockResolvedValue([]), delete: vi.fn().mockResolvedValue(true) },
    })
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...origLocation, origin: origLocation.origin, reload },
    })
    gateway = { up: false, entry: '/assets/index-NEW.js', worker: true }
    fetchMock = vi.fn(async () => {
      if (gateway.up) return { ok: true, text: async () => SHELL(gateway.entry) }
      // Gateway down. A controlling worker answers from its shell cache (the
      // entry this tab runs); with no worker the fetch fails.
      if (gateway.worker) return { ok: true, text: async () => SHELL('/assets/index-OLD.js') }
      throw new TypeError('Failed to fetch')
    })
    vi.stubGlobal('fetch', fetchMock)
    const running = document.createElement('script')
    running.type = 'module'
    running.src = '/assets/index-OLD.js'
    document.head.appendChild(running)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    _resetSafeReloadForTests()
    Object.defineProperty(window, 'location', { configurable: true, value: origLocation })
    if (origServiceWorker) Object.defineProperty(window.navigator, 'serviceWorker', origServiceWorker)
    else delete (window.navigator as { serviceWorker?: unknown }).serviceWorker
    if (origCaches) Object.defineProperty(window, 'caches', origCaches)
    else delete (window as { caches?: unknown }).caches
    window.sessionStorage.clear()
    document.querySelectorAll('script[type="module"]').forEach((el) => el.remove())
  })

  async function bootWhileGatewayIsDown() {
    installStaleShellHeal()
    await vi.advanceTimersByTimeAsync(HEAL_PROBE_DELAY_MS + 10)
    expect(reload).not.toHaveBeenCalled()
  }

  async function firstFrame(data: StatusData) {
    const { result } = renderHook(() => useBundleReload(vi.fn() as never))
    await act(async () => {
      result.current.onDashboardStatus(data)
      await vi.advanceTimersByTimeAsync(10)
    })
    return result.current
  }

  const shellFetches = () => fetchMock.mock.calls.filter(([url]) => url === '/index.html').length

  describe.each([
    ['a worker answers the probe from its cache', true],
    ['no worker, so the probe fetch fails', false],
  ])('gateway down at the boot probe, %s', (_name, worker) => {
    beforeEach(() => { gateway.worker = worker })

    it('reloads onto the new shell when the first status frame arrives', async () => {
      await bootWhileGatewayIsDown()
      expect(shellFetches()).toBe(1)
      gateway.up = true
      await firstFrame(frame())
      expect(shellFetches()).toBe(2)
      expect(reload).toHaveBeenCalledTimes(1)
      expect(unregister).toHaveBeenCalledTimes(1)
    })

    it('asks again on that first frame only', async () => {
      await bootWhileGatewayIsDown()
      gateway.up = true
      const bundle = await firstFrame(frame())
      await act(async () => {
        bundle.onDashboardStatus(frame({ sessions: 2 }))
        await vi.advanceTimersByTimeAsync(10)
      })
      expect(shellFetches()).toBe(2)
      expect(reload).toHaveBeenCalledTimes(1)
    })

    it('does not reload when the gateway serves the shell this tab runs', async () => {
      await bootWhileGatewayIsDown()
      gateway.up = true
      gateway.entry = '/assets/index-OLD.js'
      await firstFrame(frame())
      expect(shellFetches()).toBe(2)
      expect(reload).not.toHaveBeenCalled()
    })

    it('honours the reload cooldown a boot heal already used', async () => {
      await bootWhileGatewayIsDown()
      gateway.up = true
      window.sessionStorage.setItem(STAMP_KEY, String(Date.now()))
      await firstFrame(frame())
      expect(reload).not.toHaveBeenCalled()
    })

    it('does not reload again when the live shell still differs after that reload', async () => {
      await bootWhileGatewayIsDown()
      gateway.up = true
      await firstFrame(frame())
      expect(reload).toHaveBeenCalledTimes(1)
      // The reloaded page boots the same document again (the sessionStorage
      // stamp survives a reload) while the gateway still serves another shell.
      gateway.up = false
      installStaleShellHeal()
      await vi.advanceTimersByTimeAsync(HEAL_PROBE_DELAY_MS + 10)
      gateway.up = true
      await firstFrame(frame())
      expect(shellFetches()).toBe(4)
      expect(reload).toHaveBeenCalledTimes(1)
    })
  })

  it('makes no extra request on a healthy boot whose socket connects before the probe', async () => {
    gateway.up = true
    gateway.entry = '/assets/index-OLD.js'
    installStaleShellHeal()
    await vi.advanceTimersByTimeAsync(1_000)
    await firstFrame(frame())
    await vi.advanceTimersByTimeAsync(HEAL_PROBE_DELAY_MS)
    expect(shellFetches()).toBe(1)
    expect(reload).not.toHaveBeenCalled()
  })

  it('still reloads straight from a version change on a later frame', async () => {
    gateway.up = true
    gateway.entry = '/assets/index-OLD.js'
    installStaleShellHeal()
    await vi.advanceTimersByTimeAsync(HEAL_PROBE_DELAY_MS + 10)
    const bundle = await firstFrame(frame())
    await act(async () => {
      bundle.onDashboardStatus(frame({ version: '0.17.0' }))
      await vi.advanceTimersByTimeAsync(10)
    })
    expect(reload).toHaveBeenCalledTimes(1)
  })
})
