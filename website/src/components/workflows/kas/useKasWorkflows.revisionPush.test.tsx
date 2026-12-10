/**
 * The KAS state hooks read the router's state when it moved, never on a clock:
 * mounted together they share one read, make no request while time passes, and
 * read again once per invalidation of `KAS_STATE_KEY`, which is what the
 * socket's revision frame does (`useWebSocket.kasWorkflowRevision.test.ts`).
 * A step's transcript is read the same way, on its own frame. A state read
 * replaces the cached state by its content, not by its revision number, which
 * a new gateway process starts again at 0.
 */
import { act, renderHook } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../../../api/client'
import { kasApproval, kasRow } from '../../../test/kasFixtures'
import {
  KAS_STATE_KEY,
  kasStepTranscriptPrefix,
  useKasChatHasRuns,
  useKasComposerApprovals,
  useKasSidebarActivity,
  useKasState,
  useKasStepTranscript,
} from './useKasWorkflows'

vi.mock('../../../api/client', () => ({
  api: {
    kasState: vi.fn(),
    kasChatRuns: vi.fn(),
    kasStepTranscript: vi.fn(),
    workflowEngine: vi.fn(),
  },
}))

const kasState = vi.mocked(api.kasState)
const kasChatRuns = vi.mocked(api.kasChatRuns)
const kasStepTranscript = vi.mocked(api.kasStepTranscript)
const workflowEngine = vi.mocked(api.workflowEngine)

describe('KAS state hooks and the revision frame', () => {
  let qc: QueryClient
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
    kasState.mockReset()
    kasState.mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1' })], approvals: [], questions: [], revision: 1 })
    workflowEngine.mockReset()
    workflowEngine.mockResolvedValue({ engine: 'kas', backend: 'kas', kas_workflows: true, kas_backend: true })
    kasChatRuns.mockReset()
    kasChatRuns.mockResolvedValue({ runs: [] })
    kasStepTranscript.mockReset()
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: qc }, children)

  it('share one read, make none while time passes, and read once per invalidation', async () => {
    const { result } = renderHook(
      () => ({ state: useKasState(true), row: useKasSidebarActivity('chat-1'), composer: useKasComposerApprovals('chat-1') }),
      { wrapper },
    )
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    expect(result.current.state.data?.revision).toBe(1)
    expect(result.current.row?.count).toBe(1)
    expect(kasState).toHaveBeenCalledTimes(1)

    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    expect(kasState).toHaveBeenCalledTimes(1)

    kasState.mockResolvedValue({ runs: [], approvals: [], questions: [], revision: 2 })
    await act(async () => {
      void qc.invalidateQueries({ queryKey: KAS_STATE_KEY })
      await vi.advanceTimersByTimeAsync(10)
    })
    expect(kasState).toHaveBeenCalledTimes(2)
    expect(result.current.state.data?.revision).toBe(2)
    expect(result.current.row).toBeUndefined()
  })

  it("says whether the shared state holds a run of the chat, finished ones included, from the one state read", async () => {
    // Given: the shared state holds a finished run of chat-1 and none of chat-2
    kasState.mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1', status: 'completed' })], approvals: [], questions: [], revision: 1 })
    // When: the side panel asks for both chats
    const { result } = renderHook(() => ({ one: useKasChatHasRuns('chat-1'), two: useKasChatHasRuns('chat-2') }), { wrapper })
    // The engine probe answers first, then the state read it enables.
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    // Then: only chat-1 has runs, both answers from one read
    expect(result.current).toEqual({ one: true, two: false })
    expect(kasState).toHaveBeenCalledTimes(1)
    // And: once the state holds no run of chat-1, it has none
    kasState.mockResolvedValue({ runs: [], approvals: [], questions: [], revision: 2 })
    await act(async () => {
      void qc.invalidateQueries({ queryKey: KAS_STATE_KEY })
      await vi.advanceTimersByTimeAsync(10)
    })
    expect(result.current.one).toBe(false)
  })

  it("counts a finished run of an earlier gateway life from the chat's own run listing", async () => {
    // Given: a live state with no run of chat-1, after a restart, and the chat's listing with a finished one
    kasState.mockResolvedValue({ runs: [], approvals: [], questions: [], revision: 1 })
    kasChatRuns.mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1', status: 'completed' })] })
    // When: the side panel asks for chat-1
    const { result } = renderHook(() => useKasChatHasRuns('chat-1'), { wrapper })
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    // Then: the chat has runs, read from its listing
    expect(result.current).toBe(true)
    expect(kasChatRuns).toHaveBeenCalledWith('chat-1')
  })

  it('says a chat has no runs, with no state read, while Kiro Workflows is off', async () => {
    // Given: the gateway answers that workflows run on Crew's own engine, not Kiro Agent's
    workflowEngine.mockResolvedValue({ engine: 'crew', backend: 'kas', kas_workflows: false, kas_backend: true })
    // When: the side panel asks for a chat
    const { result } = renderHook(() => useKasChatHasRuns('chat-1'), { wrapper })
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    // Then: no runs, and neither the state nor the chat's listing was read
    expect(result.current).toBe(false)
    expect(kasState).not.toHaveBeenCalled()
    expect(kasChatRuns).not.toHaveBeenCalled()
  })

  it('take a read at the same revision that holds other runs and approvals, as after a gateway restart', async () => {
    // Given: the tab holds the old process's state at revision 3, one run in chat-1 with one approval.
    kasState.mockResolvedValue({
      runs: [kasRow({ workflowId: 'wf-old', slotKey: 'chat-1' })],
      approvals: [kasApproval({ key: 'ap-old', workflowId: 'wf-old' })],
      questions: [],
      revision: 3,
    })
    const { result } = renderHook(
      () => ({ state: useKasState(true), composer: useKasComposerApprovals('chat-1') }),
      { wrapper },
    )
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    expect(result.current.composer.approvals.map(a => a.key)).toEqual(['ap-old'])

    // When: the new process, whose revision started again at 0, has also reached 3 when the socket opens.
    kasState.mockResolvedValue({
      runs: [kasRow({ workflowId: 'wf-new', slotKey: 'chat-1' })],
      approvals: [kasApproval({ key: 'ap-new', workflowId: 'wf-new' })],
      questions: [],
      revision: 3,
    })
    await act(async () => {
      void qc.invalidateQueries({ queryKey: KAS_STATE_KEY })
      await vi.advanceTimersByTimeAsync(10)
    })

    // Then: the page shows the new process's run and approval.
    expect(result.current.state.data?.runs.map(r => r.workflowId)).toEqual(['wf-new'])
    expect(result.current.composer.approvals.map(a => a.key)).toEqual(['ap-new'])
  })

  it('keep the cached answer when a read brings the same state', async () => {
    // Given: the tab holds the state with one run in chat-1 and its approval.
    const answer = () => ({
      runs: [kasRow({ slotKey: 'chat-1' })],
      approvals: [kasApproval()],
      questions: [],
      revision: 4,
    })
    kasState.mockImplementation(async () => answer())
    const { result } = renderHook(
      () => ({ state: useKasState(true), composer: useKasComposerApprovals('chat-1') }),
      { wrapper },
    )
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    const before = { state: result.current.state.data, approvals: result.current.composer.approvals }

    // When: a socket open reads the state again and gets an equal answer.
    await act(async () => {
      void qc.invalidateQueries({ queryKey: KAS_STATE_KEY })
      await vi.advanceTimersByTimeAsync(10)
    })

    // Then: the hooks hand back the same objects, so nothing re-renders.
    expect(kasState).toHaveBeenCalledTimes(2)
    expect(result.current.state.data).toBe(before.state)
    expect(result.current.composer.approvals).toBe(before.approvals)
  })

  it('reads a running step\'s transcript when it changed, never on a clock', async () => {
    const transcript = (n: number) => ({
      workflowId: 'wf-1', nodeId: 'plan', sessionId: 's', title: null, agent: null, model: null,
      status: 'running', credits: null, startedAt: null, updatedAt: null, truncated: false,
      entries: Array.from({ length: n }, (_v, i) => ({ kind: 'user' as const, id: `e${i}`, ts: null, text: 'go' })),
    })
    kasStepTranscript.mockReset()
    kasStepTranscript.mockResolvedValue(transcript(1))
    const { result } = renderHook(() => useKasStepTranscript('wf-1', 'plan'), { wrapper })
    await act(async () => { await vi.advanceTimersByTimeAsync(10) })
    expect(result.current.data?.entries).toHaveLength(1)

    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    expect(kasStepTranscript).toHaveBeenCalledTimes(1)

    kasStepTranscript.mockResolvedValue(transcript(2))
    await act(async () => {
      void qc.invalidateQueries({ queryKey: kasStepTranscriptPrefix('wf-1', 'plan') })
      await vi.advanceTimersByTimeAsync(10)
    })
    expect(kasStepTranscript).toHaveBeenCalledTimes(2)
    expect(result.current.data?.entries).toHaveLength(2)
  })
})
