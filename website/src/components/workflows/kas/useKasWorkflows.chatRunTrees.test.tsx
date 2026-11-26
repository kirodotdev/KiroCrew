/**
 * `useKasChatRunTrees` reads the run listing of each chat it is given, from the
 * cache a chat's own read (`useKasChatRuns`) fills, so a run listed by project
 * gets its step tree read through its chat, and a chat is read once.
 */
import { renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../../../api/client'
import { kasRow } from '../../../test/kasFixtures'
import { useKasChatRunTrees, useKasChatRuns } from './useKasWorkflows'

vi.mock('../../../api/client', () => ({
  api: {
    kasChatRuns: vi.fn(),
  },
}))

const kasChatRuns = vi.mocked(api.kasChatRuns)

describe('useKasChatRunTrees', () => {
  let qc: QueryClient
  beforeEach(() => {
    kasChatRuns.mockReset()
    kasChatRuns.mockImplementation(async slot => ({ runs: [kasRow({ slotKey: slot })], approvals: [], revision: 1 }))
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  })

  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: qc }, children)

  it("reads each chat once, sharing the answer of the chat's own read", async () => {
    // Given: one chat's own run read already answered
    const own = renderHook(() => useKasChatRuns('chat-1', true), { wrapper })
    await waitFor(() => expect(own.result.current.isSuccess).toBe(true))
    // When: a surface asks for the run trees of that chat and another one
    renderHook(() => useKasChatRunTrees(['chat-1', 'chat-2'], true), { wrapper })
    await waitFor(() => expect(qc.getQueryState(['kas-workflows', 'chat', 'chat-2'])?.status).toBe('success'))
    // Then: only the other chat is read again, once
    expect(kasChatRuns.mock.calls).toEqual([['chat-1'], ['chat-2']])
  })

  it('reads nothing while off', () => {
    // Given / When: the trees of a chat asked for while Kiro Agent does not own workflows
    renderHook(() => useKasChatRunTrees(['chat-1'], false), { wrapper })
    // Then: no chat is read
    expect(kasChatRuns).not.toHaveBeenCalled()
    expect(qc.getQueryState(['kas-workflows', 'chat', 'chat-1'])?.fetchStatus).toBe('idle')
  })
})
