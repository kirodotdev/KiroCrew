import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import type { ChatSlot } from '../types'

const mocks = vi.hoisted(() => ({ forkChatSlot: vi.fn(), dashboardConfig: vi.fn() }))
vi.mock('../api/client', async () => {
  const { ApiError } = await import('../api/apiError')
  return {
    SEARCH_MIN_CHARS: 2,
    ApiError,
    api: new Proxy(mocks as Record<string, unknown>, {
      get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue([])),
    }),
  }
})

import { ApiError } from '../api/apiError'
import { store } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import { setActiveSlot } from '../store/chatSlice'
import { useForkSession } from '../pages/useChatPageSlotSwitches'

const SOURCE = 'chat-folder-source'

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <Provider store={store}><QueryClientProvider client={qc}>{children}</QueryClientProvider></Provider>
}

beforeEach(() => {
  const source: ChatSlot = { key: SOURCE, title: SOURCE, messages: 2, running: false, folder_id: '' }
  store.dispatch(sseSlots([source]))
  store.dispatch(setActiveSlot(SOURCE))
})
afterEach(() => {
  vi.clearAllMocks()
  store.dispatch(setActiveSlot(null))
  store.dispatch(sseSlots([]))
})

describe('a fork into a new folder refused as too large', () => {
  // The plain entry the notice would otherwise name forks into this chat's own folder.
  it.each([false, true] as const)('names the entry that was pressed (Tail-only Fork %s)', async (tailFork) => {
    mocks.dashboardConfig.mockResolvedValue({ tail_fork_enabled: tailFork })
    mocks.forkChatSlot.mockRejectedValue(new ApiError(400, 'Bad Request', JSON.stringify({ error: 'too large', code: 'fork_corpus_too_large' })))
    const showActionError = vi.fn()
    const { result } = renderHook(() => useForkSession({ activeSlot: SOURCE, dispatch: store.dispatch, showActionError }), { wrapper })

    await act(async () => { await result.current.handleFork(1, 'row-1', 'head', undefined, true) })

    expect(mocks.forkChatSlot).toHaveBeenCalledWith(SOURCE, 1, undefined, undefined, 'head', 'row-1', undefined, true)
    const said = String(showActionError.mock.calls[0]?.[0] ?? '')
    expect(said).toContain('choose “Fork into a new folder”')
    expect(said).toContain('an earlier message')
  })
})
