/** A sidebar action whose request throws shows its translated failure line, never
 *  the exception text (#60983): a fetch or JSON parse message is English internals
 *  to a reader in another language. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const mocks = vi.hoisted(() => ({
  createTagColumn: vi.fn(),
  cleanupSessions: vi.fn(),
  chatSlotsModel: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mocks }))
vi.mock('../hooks/useAvailableModels', () => ({
  useAvailableModelsQuery: () => ({ data: [], isError: false, isLoading: false }),
}))

import { useBoardColumnMutations } from '../pages/chat-sidebar/board'
import { useSessionCleanup } from '../pages/chat-sidebar/sessionCleanup'
import { useBulkModelSwitch } from '../pages/chat-sidebar/bulkModelSwitch'
import { ApiError } from '../api/apiError'
import { offlineWriteRefusal } from '../lib/paneOffline'
import { thrownNotice } from '../utils/thrownNotice'

const RAW = 'Unexpected token < in JSON at position 0'
const client = () => new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
const wrap = (qc: QueryClient) => ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={qc}>{children}</QueryClientProvider>
)

beforeEach(() => {
  mocks.createTagColumn.mockReset()
  mocks.cleanupSessions.mockReset()
  mocks.chatSlotsModel.mockReset()
})

describe('thrown request text (#60983)', () => {
  it('board lane seed reports the translated line', async () => {
    mocks.createTagColumn.mockRejectedValue(new Error(RAW))
    const setSeedError = vi.fn()
    const qc = client()
    const { result } = renderHook(() => useBoardColumnMutations({
      queryClient: qc, setBoardError: vi.fn(), orderedColumns: [], rawColumns: [], columnsReady: true,
      paintedWidthRef: { current: 260 }, widenForBoard: vi.fn(), setSeedError, setSeedErrorReport: vi.fn(),
    }), { wrapper: wrap(qc) })
    await act(async () => { await result.current.seedStateLanesMutation.mutateAsync().catch(() => undefined) })
    expect(setSeedError).toHaveBeenCalledWith('Check the connection to the gateway, then press Try again.')
  })

  it('session cleanup reports the translated line', async () => {
    mocks.cleanupSessions.mockImplementation(async (_d: number, _s: string, dry?: boolean) => {
      if (dry) return { keys: [] }
      throw new Error(RAW)
    })
    const qc = client()
    const { result } = renderHook(() => useSessionCleanup({
      cleanupOpen: false, setCleanupOpen: vi.fn(), activeSlot: null, dispatch: vi.fn(), queryClient: qc,
    }), { wrapper: wrap(qc) })
    await act(async () => { await result.current.cleanupMutation.mutateAsync().catch(() => undefined) })
    await waitFor(() => expect(result.current.cleanupError).toBe('Could not archive the sessions. Check the connection to the gateway, then try again.'))
  })

  it('bulk model switch reports the translated line', async () => {
    mocks.chatSlotsModel.mockRejectedValue(new Error(RAW))
    const qc = client()
    const { result } = renderHook(() => useBulkModelSwitch({ localSlots: [], slots: [] }), { wrapper: wrap(qc) })
    await act(async () => {
      await result.current.bulkModelMutation.mutateAsync({ model: 'auto', skipRunning: true }).catch(() => undefined)
    })
    await waitFor(() => expect(result.current.bulkModelError).toBe('Could not switch the sessions. Check the connection to the gateway, then try again.'))
  })

  it("keeps an ApiError's own message, the gateway's reason or its translated line", async () => {
    const refusal = new ApiError(400, 'That model is not offered by this harness.')
    expect(thrownNotice(refusal, 'Switch failed').message).toBe('That model is not offered by this harness.')
    await expect(offlineWriteRefusal()).rejects.toSatisfy((e: Error) => thrownNotice(e, 'Switch failed').message === e.message)
    expect(thrownNotice(new TypeError('Failed to fetch'), 'Switch failed').message).toBe('Switch failed')
  })
})
