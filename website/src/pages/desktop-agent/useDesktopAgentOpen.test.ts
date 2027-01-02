/**
 * The panel's side of `open_in_app`: a `desktop_agent_open` frame goes to the
 * app's bridge with the id, route and end only, and the gateway gets the answer.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { api } from '../../api/client'
import { handleDesktopAgentOpenFrame } from '../../hooks/useWebSocket'
import { useDesktopAgentOpen } from './useDesktopAgentOpen'

vi.mock('../../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../api/client')>()
  return { ...real, api: { ...real.api, desktopAgentOpened: vi.fn().mockResolvedValue({ ok: true }) } }
})

/** An end no test run reaches: the year 2100. */
const END = 4_102_444_800_000
const FRAME = { id: 'open-1', route: '/chat?sid=fix-login', expires_at: END }

function installBridge(openInApp?: (request: { route: string }) => Promise<boolean>) {
  const w = window as unknown as { desktopAgentAPI?: Partial<DesktopAgentAPI> }
  w.desktopAgentAPI = openInApp ? { openInApp } : {}
}

describe('useDesktopAgentOpen', () => {
  beforeEach(() => { vi.mocked(api.desktopAgentOpened).mockClear() })
  afterEach(() => { delete (window as unknown as { desktopAgentAPI?: unknown }).desktopAgentAPI })

  it('asks the bridge with the id, route and end only and answers that it opened', async () => {
    const openInApp = vi.fn().mockResolvedValue(true)
    installBridge(openInApp)
    renderHook(() => useDesktopAgentOpen())
    handleDesktopAgentOpenFrame(FRAME)
    await waitFor(() => expect(api.desktopAgentOpened).toHaveBeenCalledWith('open-1', true))
    expect(openInApp).toHaveBeenCalledTimes(1)
    expect(openInApp.mock.calls[0][0]).toEqual({ id: 'open-1', route: '/chat?sid=fix-login', expiresAt: END })
  })

  it('answers false when the app did not show it or the bridge failed', async () => {
    installBridge(vi.fn().mockResolvedValue(false))
    const { unmount } = renderHook(() => useDesktopAgentOpen())
    handleDesktopAgentOpenFrame(FRAME)
    await waitFor(() => expect(api.desktopAgentOpened).toHaveBeenCalledWith('open-1', false))
    unmount()

    vi.mocked(api.desktopAgentOpened).mockClear()
    installBridge(vi.fn().mockRejectedValue(new Error('gone')))
    renderHook(() => useDesktopAgentOpen())
    handleDesktopAgentOpenFrame({ ...FRAME, id: 'open-2' })
    await waitFor(() => expect(api.desktopAgentOpened).toHaveBeenCalledWith('open-2', false))
  })

  it.each([
    ['yes once the app took the report of a run', true, true, true],
    ['nothing where the app takes no report, as from another window of it', true, false, null],
    ['no with Ask Kiro Crew turned off in the app, and reports no run', false, true, false],
    ['no in an app from before routines, whose yes says nothing of a hidden panel', true, true, false, false],
  ])('answers a routine that starts %s', async (_what, enabled, took, answer, bringsUpRuns = true) => {
    const openInApp = vi.fn()
    const reportState = vi.fn().mockResolvedValue(took)
    const w = window as unknown as { desktopAgentAPI?: unknown }
    w.desktopAgentAPI = { openInApp, reportState, getConfig: vi.fn().mockResolvedValue({ enabled, offered: true }), ...(bringsUpRuns ? { bringsUpRuns } : {}) }
    renderHook(() => useDesktopAgentOpen())
    handleDesktopAgentOpenFrame({ id: 'run-1', run: true, expires_at: END })
    await new Promise((resolve) => setTimeout(resolve, 0))
    if (answer === null) expect(api.desktopAgentOpened).not.toHaveBeenCalled()
    else expect(api.desktopAgentOpened).toHaveBeenCalledWith('run-1', answer)
    // The app brings a hidden panel up with it: the Stop of the run is seen.
    expect(reportState.mock.calls).toEqual(enabled && bringsUpRuns ? [[{ live: true, listening: false, tray: 'rest', show: true }]] : [])
    expect(openInApp).not.toHaveBeenCalled()
  })

  it('has the panel tell the app how things are once more, in case the run never started', async () => {
    vi.useFakeTimers()
    try {
      const w = window as unknown as { desktopAgentAPI?: unknown }
      w.desktopAgentAPI = { bringsUpRuns: true, reportState: vi.fn().mockResolvedValue(true), getConfig: vi.fn().mockResolvedValue({ enabled: true, offered: true }) }
      const again = vi.fn()
      const { unmount } = renderHook(() => useDesktopAgentOpen(again))
      handleDesktopAgentOpenFrame({ id: 'run-1', run: true, expires_at: END })
      await vi.advanceTimersByTimeAsync(9_999)
      expect(again).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(1)
      expect(again).toHaveBeenCalledTimes(1)
      handleDesktopAgentOpenFrame({ id: 'run-2', run: true, expires_at: END })
      unmount()
      await vi.advanceTimersByTimeAsync(20_000)
      expect(again).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('answers false where the app has no open on its bridge', async () => {
    installBridge()
    renderHook(() => useDesktopAgentOpen())
    handleDesktopAgentOpenFrame(FRAME)
    await waitFor(() => expect(api.desktopAgentOpened).toHaveBeenCalledWith('open-1', false))
  })

  it('gives no answer from a page that is not the panel', async () => {
    // A browser tab left on /desktop-agent has no bridge; another window of the app has
    // one, and the app answers null there. Either would settle the open before the panel.
    const elsewhere = vi.fn().mockResolvedValue(null)
    for (const install of [() => {}, () => installBridge(elsewhere as never)]) {
      install()
      const { unmount } = renderHook(() => useDesktopAgentOpen())
      handleDesktopAgentOpenFrame(FRAME)
      await new Promise((resolve) => setTimeout(resolve, 0))
      unmount()
    }
    expect(elsewhere).toHaveBeenCalledTimes(1)
    expect(api.desktopAgentOpened).not.toHaveBeenCalled()
  })

  it('drops a request that is over: no open and no answer', async () => {
    const openInApp = vi.fn().mockResolvedValue(true)
    installBridge(openInApp)
    renderHook(() => useDesktopAgentOpen())
    const clock = vi.spyOn(Date, 'now').mockReturnValue(END)
    handleDesktopAgentOpenFrame(FRAME)
    clock.mockRestore()
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(openInApp).not.toHaveBeenCalled()
    expect(api.desktopAgentOpened).not.toHaveBeenCalled()
  })

  it('takes no request once the panel is gone', async () => {
    const openInApp = vi.fn().mockResolvedValue(true)
    installBridge(openInApp)
    const { unmount } = renderHook(() => useDesktopAgentOpen())
    unmount()
    handleDesktopAgentOpenFrame(FRAME)
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(openInApp).not.toHaveBeenCalled()
    expect(api.desktopAgentOpened).not.toHaveBeenCalled()
  })
})
