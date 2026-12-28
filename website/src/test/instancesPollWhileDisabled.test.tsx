/**
 * While remote crews are off, the `['instances']` read is asked once; the
 * viewport's poll also stops for a caller the list refuses (`owner_only`).
 *
 * `/api/instances` answers `403 {"code":"instances_disabled"}` and writes a
 * denied row to the security event log on every ask. The viewport's poll, the
 * default retry, React Query's own refetch when the tab is shown again and
 * auto-connect's focus refresh all asked again anyway, so an idle tab sent two
 * requests a minute and two more per return to the window. The answer is
 * re-read where it can change: the Remote Crew settings' enable action and the
 * reconnect after a gateway restart both invalidate the key, and an observer
 * mounting later (Settings opened) still asks.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClientProvider, useQuery } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { api, ApiError } from '../api/client'
import { newQueryClient } from '../api/queryClient'
import { useAutoConnectInstances } from '../hooks/useAutoConnectInstances'
import { instancesPollInterval } from '../utils/instancesDisabled'
import { createTestStore } from './helpers'

const POLL_MS = 60_000

const disabled = () => new ApiError(403, 'instances feature is disabled', JSON.stringify({ code: 'instances_disabled' }))

/** The viewport's poll and the auto-connect hook on the dashboard's own query client. */
function mount() {
  const queryClient = newQueryClient()
  const store = createTestStore()
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>
      <Provider store={store}>{children}</Provider>
    </QueryClientProvider>
  )
  renderHook(() => {
    useAutoConnectInstances()
    useQuery({ queryKey: ['instances'], queryFn: () => api.listInstances(), refetchInterval: instancesPollInterval })
  }, { wrapper })
  /** Another reader of the same key, as a Settings panel is when it opens. */
  const mountObserver = () => renderHook(() => useQuery({ queryKey: ['instances'], queryFn: () => api.listInstances() }), { wrapper })
  return { queryClient, mountObserver }
}

const elapse = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

/** What a browser dispatches when the tab is shown again: on `document`, and it
 *  bubbles to `window`, where React Query's focus manager listens. */
const showTab = () => act(() => { document.dispatchEvent(new Event('visibilitychange', { bubbles: true })) })
const focusWindow = () => act(() => { window.dispatchEvent(new Event('focus')) })

let list: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  vi.useFakeTimers()
  list = vi.spyOn(api, 'listInstances').mockImplementation(async () => { throw disabled() })
  vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [] })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('the instances read while the feature is off', () => {
  it('is asked once, not on the retry, the poll, a window focus or the tab being shown', async () => {
    mount()
    await elapse(0)
    expect(list).toHaveBeenCalledTimes(1)
    // The retry ladder's one retry lands about a second later.
    await elapse(2_000)
    expect(list).toHaveBeenCalledTimes(1)
    await elapse(POLL_MS)
    await elapse(POLL_MS)
    expect(list).toHaveBeenCalledTimes(1)
    focusWindow()
    showTab()
    await elapse(0)
    expect(list).toHaveBeenCalledTimes(1)
  })

  it('is asked again when the key is invalidated, as enabling the feature and a reconnect do', async () => {
    const { queryClient } = mount()
    await elapse(2_000)
    expect(list).toHaveBeenCalledTimes(1)
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['instances'] }) })
    expect(list).toHaveBeenCalledTimes(2)
  })

  it('is asked again by a reader that mounts later, so Settings shows the current answer', async () => {
    const { mountObserver } = mount()
    await elapse(2_000)
    expect(list).toHaveBeenCalledTimes(1)
    mountObserver()
    await elapse(0)
    expect(list).toHaveBeenCalledTimes(2)
  })

  it('keeps polling and refreshing on focus once the list answers', async () => {
    list.mockImplementation(async () => ({ active: true, instances: [], warm_set_cap: 5 }) as never)
    mount()
    await elapse(0)
    expect(list).toHaveBeenCalledTimes(1)
    await elapse(POLL_MS)
    expect(list).toHaveBeenCalledTimes(2)
    focusWindow()
    await elapse(0)
    expect(list).toHaveBeenCalledTimes(3)
  })
})

describe('the instances read a caller is refused (owner_only, a Shared Crew teammate)', () => {
  it('is not polled while the list refuses this caller', async () => {
    list.mockImplementation(async () => {
      throw new ApiError(403, 'owner authorization required', JSON.stringify({ error: 'owner authorization required', code: 'owner_only' }))
    })
    mount()
    await elapse(2_000)
    expect(list).toHaveBeenCalledTimes(1)
    await elapse(POLL_MS)
    await elapse(POLL_MS)
    expect(list).toHaveBeenCalledTimes(1)
  })
})
