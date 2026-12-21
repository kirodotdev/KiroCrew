/**
 * The last reader of a slot to leave drops its cached page and its shown mark;
 * a reader still observing the slot keeps both.
 */
import { describe, it, expect, vi } from 'vitest'
import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { clearSlotHydrated } from '../store/chatSlice'
import { slotMessagesQueryKey } from '../api/slotMessagesQuery'
import { releasePaneSlotLater } from './releasePaneSlot'

const KEY = slotMessagesQueryKey('member-radar', 50)

describe('releasePaneSlotLater', () => {
  it('drops the page and the mark once nobody reads the slot', async () => {
    const qc = new QueryClient()
    qc.setQueryData(KEY, { messages: [] })
    const dispatch = vi.fn()
    releasePaneSlotLater(qc, dispatch as never, 'member-radar')
    await Promise.resolve()
    expect(qc.getQueryData(KEY)).toBeUndefined()
    expect(dispatch).toHaveBeenCalledWith(clearSlotHydrated('member-radar'))
  })

  it('keeps both while another reader still observes the slot', async () => {
    const qc = new QueryClient()
    qc.setQueryData(KEY, { messages: [] })
    const unsubscribe = new QueryObserver(qc, { queryKey: KEY, queryFn: () => ({ messages: [] }), staleTime: Infinity, enabled: false }).subscribe(() => {})
    const dispatch = vi.fn()
    releasePaneSlotLater(qc, dispatch as never, 'member-radar')
    await Promise.resolve()
    expect(qc.getQueryData(KEY)).toEqual({ messages: [] })
    expect(dispatch).not.toHaveBeenCalled()
    unsubscribe()
  })
})
