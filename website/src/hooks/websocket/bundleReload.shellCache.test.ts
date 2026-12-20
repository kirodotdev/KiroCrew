/**
 * The reload on a new gateway version or bundle, in the desktop shell: the
 * shell evicts the dashboard origin's HTTP cache first, since a reload reads
 * that cache and an entry the old build left there can bring the window back
 * blank (only Force Reload got past it). A browser reloads at once, as before.
 */
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { configureStore } from '@reduxjs/toolkit'
import dashboardReducer, { sseStatus } from '../../store/dashboardSlice'
import { useBundleReload } from './bundleReload'
import type { StatusData } from '../../types'

function frame(over: Partial<StatusData> = {}): StatusData {
  return { uptime: '1m', sessions: 1, version: '1.0.0', bundle_id: 'b1', ...over } as unknown as StatusData
}

function setup() {
  const store = configureStore({ reducer: { dashboard: dashboardReducer } })
  const actions: string[] = []
  const dispatch = vi.fn((a: { type: string }) => { actions.push(a.type); return store.dispatch(a) })
  const { result } = renderHook(() => useBundleReload(dispatch as never, () => store.getState().dashboard))
  return { bundle: result.current, statusDispatches: () => actions.filter(t => t === sseStatus.type).length }
}

describe('useBundleReload: the reload onto a new build', () => {
  const origLocation = window.location
  let reload: ReturnType<typeof vi.fn>

  beforeEach(() => {
    reload = vi.fn()
    Object.defineProperty(window, 'location', { configurable: true, value: { ...origLocation, reload } })
  })
  afterEach(() => {
    delete (window as unknown as { electronAPI?: unknown }).electronAPI
    Object.defineProperty(window, 'location', { configurable: true, value: origLocation })
  })

  it('reloads at once in a browser, with no desktop bridge', () => {
    const { bundle } = setup()
    bundle.onDashboardStatus(frame())
    bundle.onDashboardStatus(frame({ version: '1.1.0' }))
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it("asks the desktop shell to evict the origin's HTTP cache, then reloads", async () => {
    let answer: (v: boolean) => void = () => {}
    const clearShellHttpCache = vi.fn(() => new Promise<boolean>((resolve) => { answer = resolve }))
    ;(window as unknown as { electronAPI?: unknown }).electronAPI = { clearShellHttpCache }
    const { bundle, statusDispatches } = setup()
    bundle.onDashboardStatus(frame())
    expect(statusDispatches()).toBe(1)

    bundle.onDashboardStatus(frame({ bundle_id: 'b2' }))
    expect(clearShellHttpCache).toHaveBeenCalledTimes(1)
    expect(reload).not.toHaveBeenCalled()

    // Frames that arrive while the shell purges change nothing on a page that
    // is about to leave, and start no second purge.
    bundle.onDashboardStatus(frame({ bundle_id: 'b3', sessions: 4 }))
    expect(clearShellHttpCache).toHaveBeenCalledTimes(1)
    expect(statusDispatches()).toBe(1)

    answer(true)
    await vi.waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
  })

  it('keeps status frames flowing when a beforeunload guard cancels the reload', async () => {
    // An unsaved editor's `beforeunload` guard cancels the reload, so the page
    // stays open: `reload` here returns and the page is still this one.
    ;(window as unknown as { electronAPI?: unknown }).electronAPI = {
      clearShellHttpCache: vi.fn().mockResolvedValue(true),
    }
    const { bundle, statusDispatches } = setup()
    bundle.onDashboardStatus(frame())
    bundle.onDashboardStatus(frame({ bundle_id: 'b2' }))
    await vi.waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(statusDispatches()).toBe(1)

    bundle.onDashboardStatus(frame({ bundle_id: 'b2', sessions: 7 }))
    expect(statusDispatches()).toBe(2)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('still reloads when the shell refuses the purge', async () => {
    ;(window as unknown as { electronAPI?: unknown }).electronAPI = {
      clearShellHttpCache: vi.fn().mockRejectedValue(new Error('restricted to the local dashboard')),
    }
    const { bundle } = setup()
    bundle.onDashboardStatus(frame())
    bundle.onDashboardStatus(frame({ version: '2.0.0' }))
    await vi.waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
  })
})
