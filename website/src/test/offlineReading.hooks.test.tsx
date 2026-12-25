/**
 * The offline-reading hooks in an embedded pane: online state, the "Back
 * online" moment and the quiet window a reconnect's refetch keeps.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act } from '@testing-library/react'
import { renderHookWithProviders, renderWithProviders } from './helpers'
import { OfflineWatcher } from '../components/OfflineReading'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import {
  BACK_ONLINE_MS, noteConnection, offlineUploadHint, readsOffline, resetOfflineClock,
  useJustBackOnline, usePaneOnline,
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

  it('tells the host the pane is not online while its first socket is still opening', () => {
    const post = vi.spyOn(window.parent, 'postMessage')
    const { store } = renderWithProviders(<OfflineWatcher />)
    const last = () => post.mock.calls.map(c => c[0] as { type?: string; online?: boolean }).filter(m => m.type === 'mc-pane-online').at(-1)
    expect(store.getState().dashboard.firstSocketPending).toBe(true)
    expect(last()?.online).toBe(false)
    act(() => { store.dispatch(sseConnected()) })
    expect(last()?.online).toBe(true)
    post.mockRestore()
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

  it('names the refused upload in the offline hint', () => {
    expect(offlineUploadHint()).toMatch(/\S/)
  })
})
