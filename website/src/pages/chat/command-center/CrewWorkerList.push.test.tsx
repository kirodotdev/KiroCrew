/**
 * The worker list is re-read when the slot store says the crew moved: the session
 * tree's lineage push, a conductor's `crew_work` push, a worker's state. A row of
 * another crew moves nothing, and a burst is one re-read.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../../../test/helpers'
import { sseAutomation, sseWorkflowEvent } from '../../../store/chatSlice'
import { sseSlotPatch } from '../../../store/dashboardSlice'
import type { ChatSlot, CrewWorkFacts } from '../../../types'
import { useCrewRootAttention } from '../../../components/crew/useCrewRootAttention'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn() }))
vi.mock('../../../api/client', () => ({ api }))

import { CREW_WORKERS_PUSH_COALESCE_MS, crewWorkersPushKey, crewWorkersRuntimePushKey, useCrewWorkerSummary } from './CrewWorkerList'

const SLOTS = [
  { key: 'root', title: 'Lead', crew_mode_root: true },
  { key: 'w1', title: 'Worker one', crew_root: 'root', created_by: 'root', running: false },
  { key: 'sub', title: 'Sub-conductor', crew_root: 'root', created_by: 'root', running: true },
  { key: 'g1', title: 'Grandchild', crew_root: 'root', created_by: 'sub', running: true },
  { key: 'other', title: 'Not in the crew', running: false },
] as unknown as ChatSlot[]

function Summary() {
  useCrewWorkerSummary('root')
  return null
}

function renderSummary() {
  api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore({ dashboard: { slots: SLOTS } } as never)
  render(<QueryClientProvider client={qc}><Provider store={store}><Summary /><Summary /></Provider></QueryClientProvider>)
  return store
}

async function settle() {
  await act(async () => { await vi.advanceTimersByTimeAsync(CREW_WORKERS_PUSH_COALESCE_MS + 50) })
}

describe('crewWorkersPushKey', () => {
  it('moves with a crew row and the root crew_work, not with another row', () => {
    const base = crewWorkersPushKey(SLOTS, 'root')
    const running = SLOTS.map(s => (s.key === 'w1' ? { ...s, running: true } : s))
    const work = SLOTS.map(s => (s.key === 'root' ? { ...s, crew_work: { open: 1, person: 0, person_workers: [], items: [] } } : s))
    const other = SLOTS.map(s => (s.key === 'other' ? { ...s, running: true } : s))
    expect(crewWorkersPushKey(running, 'root')).not.toBe(base)
    expect(crewWorkersPushKey(work as ChatSlot[], 'root')).not.toBe(base)
    expect(crewWorkersPushKey(other, 'root')).toBe(base)
  })

  it('moves on a Bot thread when an app wakes that Bot, not another Bot', () => {
    const thread = { key: 'dm-ada', title: 'Ada', mode: 'member', agent: 'ada' } as unknown as ChatSlot
    const base = crewWorkersPushKey([thread], 'dm-ada')
    const wake = { key: 'resp-g-w1', agent: 'ada', running: true } as unknown as ChatSlot
    expect(crewWorkersPushKey([thread, wake], 'dm-ada')).not.toBe(base)
    expect(crewWorkersPushKey([thread, { ...wake, agent: 'bob' }], 'dm-ada')).toBe(base)
  })

  it('moves with crew workflows and automations, not another session\'s', () => {
    const store = createTestStore({ dashboard: { slots: SLOTS } } as never)
    const base = crewWorkersRuntimePushKey(store.getState(), 'root')
    store.dispatch(sseWorkflowEvent({ run_id: 'wf-1', session_key: 'w1', type: 'run_started', data: { name: 'Review' } }))
    const workflow = crewWorkersRuntimePushKey(store.getState(), 'root')
    expect(workflow).not.toBe(base)
    store.dispatch(sseWorkflowEvent({ run_id: 'wf-other', session_key: 'other', type: 'run_started', data: { name: 'Other' } }))
    expect(crewWorkersRuntimePushKey(store.getState(), 'root')).toBe(workflow)
    store.dispatch(sseAutomation({ kind: 'legacy_goal_loop', id: 'loop-1', slotKey: 'sub', message: '', idleSecs: 60, maxCycles: 0, cycleCount: 1, active: true, lastFireAt: 0, stoppedReason: '' }))
    expect(crewWorkersRuntimePushKey(store.getState(), 'root')).not.toBe(workflow)
  })

  it("moves with a worker's own question, not with its run's wait", () => {
    const base = crewWorkersPushKey(SLOTS, 'root')
    const w1As = (over: Partial<ChatSlot>) => SLOTS.map(s => (s.key === 'w1' ? { ...s, ...over } : s))
    expect(crewWorkersPushKey(w1As({ needs_input: true, own_needs_input: false }), 'root')).toBe(base)
    expect(crewWorkersPushKey(w1As({ needs_input: true, own_needs_input: true }), 'root')).not.toBe(base)
    // A gateway that sends no own_needs_input: its needs_input counts.
    expect(crewWorkersPushKey(w1As({ needs_input: true }), 'root')).not.toBe(base)
  })

  it("moves with a sub-conductor's crew_work, not with another crew's", () => {
    const work = { open: 1, person: 0, person_workers: [], items: [] }
    const base = crewWorkersPushKey(SLOTS, 'root')
    const sub = SLOTS.map(s => (s.key === 'sub' ? { ...s, crew_work: work } : s))
    const other = SLOTS.map(s => (s.key === 'other' ? { ...s, crew_work: work } : s))
    expect(crewWorkersPushKey(sub as ChatSlot[], 'root')).not.toBe(base)
    expect(crewWorkersPushKey(other as ChatSlot[], 'root')).toBe(base)
  })
})

describe('useCrewWorkerSummary push', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.clearAllMocks()
  })

  it('re-reads once on a pushed crew change and not on another row', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const store = renderSummary()
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(1))

    act(() => { store.dispatch(sseSlotPatch({ slots: [{ key: 'other', running: true }] })) })
    await settle()
    expect(api.crewWorkers).toHaveBeenCalledTimes(1)

    // A worker's turn starting and the root's ledger moving, in one burst: one read.
    act(() => {
      store.dispatch(sseSlotPatch({ slots: [{ key: 'w1', running: true }] }))
      store.dispatch(sseSlotPatch({ slots: [{ key: 'root', crew_work: { open: 1, person: 0, person_workers: [], items: [] } }] }))
    })
    await settle()
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(2))

    // The session tree's lineage push re-parents the worker.
    act(() => { store.dispatch(sseSlotPatch({ slots: [{ key: 'w1', parent: { slot: 'other', key: 'other' } }] })) })
    await settle()
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(3))
  })

  it('re-reads once when a worker workflow starts', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const store = renderSummary()
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(1))

    act(() => { store.dispatch(sseWorkflowEvent({ run_id: 'wf-1', session_key: 'w1', type: 'run_started', data: { name: 'Review' } })) })
    await settle()
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(2))
  })

  it("re-reads once when a grandchild's report moves its sub-conductor's ledger mid-turn", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const store = renderSummary()
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(1))

    // Both turns keep running: only the sub-conductor's ledger moves, twice in a burst.
    act(() => {
      store.dispatch(sseSlotPatch({ slots: [{ key: 'sub', crew_work: { open: 1, person: 0, person_workers: [], items: [{ worker: 'g1', stale_at_ms: 0 }] } }] }))
      store.dispatch(sseSlotPatch({ slots: [{ key: 'sub', crew_work: { open: 1, person: 1, person_workers: ['g1'], items: [] } }] }))
    })
    await settle()
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(2))

    // The same summary pushed again moves nothing.
    act(() => { store.dispatch(sseSlotPatch({ slots: [{ key: 'sub', crew_work: { open: 1, person: 1, person_workers: ['g1'], items: [] } }] })) })
    await settle()
    expect(api.crewWorkers).toHaveBeenCalledTimes(2)
  })

  it("re-reads once when a remote worker's running bound passes with no push", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const now = Date.UTC(2026, 10, 2, 12, 0)
    vi.setSystemTime(now)
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const work: CrewWorkFacts = { open: 1, person: 0, person_workers: [], items: [{ worker: '', stale_at_ms: 0, remote_running_until_ms: now + 30_000 }] }
    const slots = SLOTS.map(s => (s.key === 'root' ? { ...s, crew_work: work } : s))
    function Attention() {
      useCrewRootAttention('root', work)
      return null
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore({ dashboard: { slots } } as never)
    render(<QueryClientProvider client={qc}><Provider store={store}><Attention /></Provider></QueryClientProvider>)
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(1))
    await settle()
    expect(api.crewWorkers).toHaveBeenCalledTimes(1)

    await act(async () => { await vi.advanceTimersByTimeAsync(30_000 + 50) })
    await settle()
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(2))
    await settle()
    expect(api.crewWorkers).toHaveBeenCalledTimes(2)
  })

  it("re-reads once at a sub-conductor's remote running bound with no row clock mounted", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const now = Date.UTC(2026, 10, 2, 12, 0)
    vi.setSystemTime(now)
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const work: CrewWorkFacts = { open: 1, person: 0, person_workers: [], items: [{ worker: '', stale_at_ms: 0, remote_running_until_ms: now + 30_000 }] }
    const slots = SLOTS.map(s => (s.key === 'sub' ? { ...s, crew_work: work } : s))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore({ dashboard: { slots } } as never)
    render(<QueryClientProvider client={qc}><Provider store={store}><Summary /></Provider></QueryClientProvider>)
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(1))
    await settle()
    expect(api.crewWorkers).toHaveBeenCalledTimes(1)

    await act(async () => { await vi.advanceTimersByTimeAsync(30_000 + 50) })
    await settle()
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(2))
    await settle()
    expect(api.crewWorkers).toHaveBeenCalledTimes(2)
  })

  it('re-reads a cached list once on remount when the crew moved while unmounted', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const store = createTestStore({ dashboard: { slots: SLOTS } } as never)
    const ui = <QueryClientProvider client={qc}><Provider store={store}><Summary /><Summary /></Provider></QueryClientProvider>
    const first = render(ui)
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(1))
    await settle()
    expect(api.crewWorkers).toHaveBeenCalledTimes(1)
    first.unmount()

    act(() => { store.dispatch(sseSlotPatch({ slots: [{ key: 'w1', running: true }] })) })
    render(ui)
    await settle()
    await waitFor(() => expect(api.crewWorkers).toHaveBeenCalledTimes(2))
    await settle()
    expect(api.crewWorkers).toHaveBeenCalledTimes(2)
  })
})
