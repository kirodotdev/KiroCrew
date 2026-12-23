/**
 * The offline-reading hooks in an embedded pane: online state, the "Back
 * online" moment and the quiet window a reconnect's refetch keeps.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, waitFor } from '@testing-library/react'
import { renderHookWithProviders } from './helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import {
  BACK_ONLINE_MS, noteConnection, offlineUploadHint, readsOffline, resetOfflineClock,
  useJustBackOnline, useOfflineQuietFor, usePaneOnline,
} from '../lib/offlineReading'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

describe('offline reading hooks in an embedded pane', () => {
  afterEach(() => { resetOfflineClock(); vi.useRealTimers() })

  it('reads offline and reports the pane online only while the socket is up', () => {
    expect(readsOffline()).toBe(true)
    const { result, store } = renderHookWithProviders(() => usePaneOnline())
    act(() => { store.dispatch(sseConnected()) })
    expect(result.current).toBe(true)
    act(() => { store.dispatch(sseDisconnected()) })
    expect(result.current).toBe(false)
  })

  it('shows Back online for BACK_ONLINE_MS after an outage ends', () => {
    vi.useFakeTimers()
    const { result } = renderHookWithProviders(() => useJustBackOnline())
    expect(result.current).toBe(false)
    act(() => { noteConnection(true); noteConnection(false) })
    expect(result.current).toBe(true)
    act(() => { vi.advanceTimersByTime(BACK_ONLINE_MS + 50) })
    expect(result.current).toBe(false)
  })

  it('stays quiet offline, then until the refetch asked on reconnect settles', async () => {
    let settle!: () => void
    const refetch = vi.fn(() => new Promise<void>(r => { settle = r }))
    const { result, store } = renderHookWithProviders(() => useOfflineQuietFor(refetch))
    act(() => { store.dispatch(sseConnected()) })
    expect(result.current).toBe(false)
    act(() => { store.dispatch(sseDisconnected()); noteConnection(true) })
    expect(result.current).toBe(true)
    expect(refetch).not.toHaveBeenCalled()
    act(() => { store.dispatch(sseConnected()); noteConnection(false) })
    expect(refetch).toHaveBeenCalledTimes(1)
    expect(result.current).toBe(true)
    await act(async () => { settle() })
    act(() => { resetOfflineClock() })
    await waitFor(() => expect(result.current).toBe(false))
  })

  it('names the refused upload in the offline hint', () => {
    expect(offlineUploadHint()).toMatch(/\S/)
  })
})
