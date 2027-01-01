/**
 * A step note's row reads its step's status from the one shared state read
 * while the router holds the run, and from the chat's own run listing once it
 * does not, with no request of its own.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../../../api/client'
import type { KasRunNode } from '../../../api/client'
import { kasRow } from '../../../test/kasFixtures'
import { KAS_ENGINE_KEY, KAS_STATE_KEY, useKasState, useKasStepStatus } from './useKasWorkflows'

vi.mock('../../../api/client', () => ({
  api: {
    kasState: vi.fn(),
    kasChatRuns: vi.fn(),
    workflowEngine: vi.fn(),
  },
}))

const kasState = vi.mocked(api.kasState)
const kasChatRuns = vi.mocked(api.kasChatRuns)
const workflowEngine = vi.mocked(api.workflowEngine)

const finished = (n: KasRunNode): KasRunNode => ({ ...n, status: 'completed', children: n.children.map(finished) })
const finishedRow = () => {
  const done = kasRow({ slotKey: 'chat-1', status: 'completed' })
  return { ...done, nodes: done.nodes.map(finished) }
}

describe('useKasStepStatus', () => {
  let qc: QueryClient
  beforeEach(() => {
    kasState.mockReset()
    kasChatRuns.mockReset()
    workflowEngine.mockReset()
    workflowEngine.mockResolvedValue({ engine: 'kas', backend: 'kas', kas_workflows: true, kas_backend: true })
    kasChatRuns.mockResolvedValue({ runs: [] })
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  })

  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: qc }, children)

  it('follows the shared state read: running, then completed once the state says so', async () => {
    // Given: the live state holds the chat's run with its review step running
    kasState.mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1' })], approvals: [], questions: [], revision: 1 })
    const { result } = renderHook(() => ({ status: useKasStepStatus('chat-1', 'wf-1', 'review'), state: useKasState(true) }), { wrapper })
    await waitFor(() => expect(result.current.status).toBe('running'))
    // When: the run finishes and the revision frame re-reads the state
    kasState.mockResolvedValue({ runs: [finishedRow()], approvals: [], questions: [], revision: 2 })
    await act(async () => {
      await qc.invalidateQueries({ queryKey: KAS_STATE_KEY })
    })
    // Then: the row reads completed, from one state read per revision shared with the other reader
    await waitFor(() => expect(result.current.status).toBe('completed'))
    expect(kasState).toHaveBeenCalledTimes(2)
  })

  it("reads a run the state no longer holds from the chat's run listing", async () => {
    // Given: a live state without the run, and the chat's listing with it finished
    kasState.mockResolvedValue({ runs: [], approvals: [], questions: [], revision: 1 })
    kasChatRuns.mockResolvedValue({ runs: [finishedRow()] })
    // When: a note row of that run's review step reads its status
    const { result } = renderHook(() => useKasStepStatus('chat-1', 'wf-1', 'review'), { wrapper })
    // Then: it is the listed run's, read with the chat's slot
    await waitFor(() => expect(result.current).toBe('completed'))
    expect(kasChatRuns).toHaveBeenCalledWith('chat-1')
  })

  it('reads null with no request for a note that names no run', async () => {
    // Given: a gateway whose workflows are Kiro Agent's
    kasState.mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1' })], approvals: [], questions: [], revision: 1 })
    // When: a note row with no run id reads its status, and the engine probe answers
    const { result } = renderHook(() => useKasStepStatus('chat-1', null, 'review'), { wrapper })
    await waitFor(() => expect(qc.getQueryState(KAS_ENGINE_KEY)?.status).toBe('success'))
    // Then: it reads null and asked for neither the state nor the listing
    expect(result.current).toBeNull()
    expect(kasState).not.toHaveBeenCalled()
    expect(kasChatRuns).not.toHaveBeenCalled()
  })

  it("reads null with no request while the gateway's workflows are Crew's own", async () => {
    // Given: a gateway that answers the engine probe with Crew's engine
    workflowEngine.mockResolvedValue({ engine: 'crew', backend: 'kiro', kas_workflows: false, kas_backend: false })
    // When: a note row reads its step's status, and the engine probe answers
    const { result } = renderHook(() => useKasStepStatus('chat-1', 'wf-1', 'review'), { wrapper })
    await waitFor(() => expect(qc.getQueryState(KAS_ENGINE_KEY)?.status).toBe('success'))
    // Then: it reads null and asked for neither the state nor the listing
    expect(result.current).toBeNull()
    expect(kasState).not.toHaveBeenCalled()
    expect(kasChatRuns).not.toHaveBeenCalled()
  })
})
