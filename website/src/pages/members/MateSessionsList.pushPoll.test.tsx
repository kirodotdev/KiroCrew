/**
 * A Bot's Sessions list reads the same worker list (`['crew-workers', root]`) the
 * chat page's Crew panel reads. The slot store already says when a mate's session
 * moves (`useCrewWorkersPush`, keyed on `mate_root`), so the list re-reads on that
 * push and keeps only the panel's slow fallback timer, not a 10 s poll.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createConnectedTestStore } from '../../test/helpers'
import { sseSlotPatch } from '../../store/dashboardSlice'
import { resetCrewWorkersPoll } from '../../lib/crewWorkersPoll'
import {
  CREW_WORKERS_FAILED_POLL_MS, CREW_WORKERS_FALLBACK_POLL_MS, CREW_WORKERS_PUSH_COALESCE_MS,
} from '../chat/command-center/CrewWorkerList'
import { ApiError } from '../../api/apiError'
import type { ChatSlot, CrewWorker } from '../../types'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), crewWorkerRecap: vi.fn() }))
vi.mock('../../api/client', () => ({ api }))

import MateSessionsList from './MateSessionsList'

const MATE = 'dm-ada'

const SLOTS = [
  { key: MATE, title: 'Ada' },
  { key: 'm1', title: 'Release notes', mate_root: MATE, created_by: MATE, running: true },
  { key: 'other', title: 'Someone else', running: false },
] as unknown as ChatSlot[]

function worker(key: string, over: Partial<CrewWorker> = {}): CrewWorker {
  return { key, title: key, agent: 'kirocrew', status: 'idle', group: 'waiting', last_activity: '', ledger_item: '', created_by: MATE, ...over }
}

function Tab() {
  return (
    <MateSessionsList root={MATE} mateName="Ada" liveSlots={SLOTS} slotsLoaded
      empty={<p data-testid="empty">empty</p>} onOpen={() => {}} onOpenKey={() => {}} />
  )
}

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createConnectedTestStore({ dashboard: { slots: SLOTS } } as never)
  render(<QueryClientProvider client={qc}><Provider store={store}><Tab /></Provider></QueryClientProvider>)
  return store
}

beforeEach(() => {
  resetCrewWorkersPoll()
  api.crewWorkers.mockReset()
  api.crewWorkers.mockResolvedValue({
    root: MATE, root_kind: 'mate', workers: [worker('m1', { title: 'Release notes', group: 'working', status: 'working' })],
  })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('MateSessionsList reads on the store push, not on a 10 s poll', () => {
  it('reads the list once more in a minute while nothing moves', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    mount()
    await screen.findByText('Release notes')
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(1))
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_WORKERS_FALLBACK_POLL_MS + 500) })
    // The open read plus the Crew panel's fallback read. A 10 s poll is 7.
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(2))
  })

  it('re-reads within a second when the store says a mate session moved', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const store = mount()
    await screen.findByText('Release notes')
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(sseSlotPatch({ slots: [{ key: 'm1', running: false }] })) })
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_WORKERS_PUSH_COALESCE_MS + 750) })
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(2))
  })

  it('reads nothing more for another session moving', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const store = mount()
    await screen.findByText('Release notes')
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(sseSlotPatch({ slots: [{ key: 'other', running: true }] })) })
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_WORKERS_PUSH_COALESCE_MS * 20) })
    expect(api.crewWorkers).toHaveBeenCalledTimes(1)
  })

  it('still asks a failed read again soon, so its notice can go', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    api.crewWorkers.mockRejectedValue(new ApiError(500, 'boom', '{}'))
    mount()
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(1))
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_WORKERS_FAILED_POLL_MS + 500) })
    expect(api.crewWorkers.mock.calls.length).toBeGreaterThan(1)
  })
})
