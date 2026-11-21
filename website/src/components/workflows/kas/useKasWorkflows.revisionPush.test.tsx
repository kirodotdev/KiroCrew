/**
 * The KAS state hooks read the router's state when it moved, never on a clock:
 * mounted together they share one read, make no request while time passes, and
 * read again once per invalidation of `KAS_STATE_KEY`, which is what the
 * socket's revision frame does (`useWebSocket.kasWorkflowRevision.test.ts`).
 */
import { act, renderHook } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../../../api/client'
import { kasRow } from '../../../test/kasFixtures'
import { KAS_STATE_KEY, useKasComposerApprovals, useKasSidebarActivity, useKasState } from './useKasWorkflows'

vi.mock('../../../api/client', () => ({
  api: {
    kasState: vi.fn(),
    workflowEngine: vi.fn(),
  },
}))

const kasState = vi.mocked(api.kasState)
const workflowEngine = vi.mocked(api.workflowEngine)

describe('KAS state hooks and the revision frame', () => {
  let qc: QueryClient
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
    kasState.mockReset()
    kasState.mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1' })], approvals: [], questions: [], revision: 1 })
    workflowEngine.mockReset()
    workflowEngine.mockResolvedValue({ engine: 'kas', backend: 'kas', kas_workflows: true, kas_backend: true })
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
})
