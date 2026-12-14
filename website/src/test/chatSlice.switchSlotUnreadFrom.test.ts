/**
 * Opening a chat whose reply was marked unread asks the chat page to land on
 * that reply, and is the read that clears the mark.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'
import { renderHook } from '@testing-library/react'

import { api } from '../api/client'
import chatReducer, { switchSlot } from '../store/chatSlice'
import dashboardReducer, { markSlotUnread, markSlotUnreadFrom } from '../store/dashboardSlice'
import { clearMessageJump, usePendingMessageJump } from '../lib/pendingMessageJump'

vi.mock('../api/client')

const makeStore = () => configureStore({ reducer: { chat: chatReducer, dashboard: dashboardReducer } })
/** A store whose tab already has a chat open, the way a reader marks a reply and moves on. */
const storeWithOpenChat = async (open = 'slot-b') => {
  const store = makeStore()
  await store.dispatch(switchSlot(open) as never)
  return store
}
const pendingJump = () => renderHook(() => usePendingMessageJump()).result.current

describe('switchSlot on a chat with a reply marked unread', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    clearMessageJump(null)
    ;(api.chatSlotDetail as ReturnType<typeof vi.fn>).mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] })
  })

  it('files a jump to the marked reply and clears the mark', async () => {
    const store = await storeWithOpenChat()
    store.dispatch(markSlotUnreadFrom({ slot: 'slot-a', ts: '2026-12-14T09:00:00+00:00', mid: 'm-2' }))
    await store.dispatch(switchSlot('slot-a') as never)
    expect(pendingJump()).toEqual({ slotKey: 'slot-a', ts: '2026-12-14T09:00:00+00:00', mid: 'm-2' })
    const { unreadFrom, unreadSlots } = store.getState().dashboard
    expect(unreadFrom['slot-a']).toBeUndefined()
    expect(unreadSlots).not.toContain('slot-a')
  })

  it('leaves another chat\'s mark alone and files no jump for it', async () => {
    const store = await storeWithOpenChat('slot-c')
    store.dispatch(markSlotUnreadFrom({ slot: 'slot-b', ts: '2026-12-14T09:00:00+00:00' }))
    await store.dispatch(switchSlot('slot-a') as never)
    expect(pendingJump()).toBeNull()
    expect(store.getState().dashboard.unreadFrom['slot-b']).toEqual({ ts: '2026-12-14T09:00:00+00:00' })
  })

  it('files nothing for a chat marked unread as a whole', async () => {
    const store = await storeWithOpenChat()
    store.dispatch(markSlotUnread('slot-a'))
    await store.dispatch(switchSlot('slot-a') as never)
    expect(pendingJump()).toBeNull()
  })

  it('keeps the mark when the chat is already the open one: the page mounting again is not a return', async () => {
    const store = await storeWithOpenChat('slot-a')
    store.dispatch(markSlotUnreadFrom({ slot: 'slot-a', ts: '2026-12-14T09:00:00+00:00', mid: 'm-2' }))
    await store.dispatch(switchSlot('slot-a') as never)
    expect(pendingJump()).toBeNull()
    const { unreadFrom, unreadSlots } = store.getState().dashboard
    expect(unreadFrom['slot-a']).toEqual({ ts: '2026-12-14T09:00:00+00:00', mid: 'm-2' })
    expect(unreadSlots).toContain('slot-a')
  })

  it('keeps the mark on the first chat a page load opens: a reload putting its chat back', async () => {
    const store = makeStore()
    store.dispatch(markSlotUnreadFrom({ slot: 'slot-a', ts: '2026-12-14T09:00:00+00:00' }))
    await store.dispatch(switchSlot('slot-a') as never)
    expect(pendingJump()).toBeNull()
    expect(store.getState().dashboard.unreadFrom['slot-a']).toEqual({ ts: '2026-12-14T09:00:00+00:00' })
    expect(store.getState().dashboard.unreadSlots).toContain('slot-a')
  })

  it('reads the mark once the reader has been to another chat after that load', async () => {
    const store = makeStore()
    store.dispatch(markSlotUnreadFrom({ slot: 'slot-a', ts: '2026-12-14T09:00:00+00:00' }))
    await store.dispatch(switchSlot('slot-a') as never)
    await store.dispatch(switchSlot('slot-b') as never)
    await store.dispatch(switchSlot('slot-a') as never)
    expect(pendingJump()).toEqual({ slotKey: 'slot-a', ts: '2026-12-14T09:00:00+00:00' })
    expect(store.getState().dashboard.unreadFrom['slot-a']).toBeUndefined()
    expect(store.getState().dashboard.unreadSlots).not.toContain('slot-a')
  })

  it('still reads a chat-level mark on the open chat and on the first chat of a load, as before', async () => {
    const first = makeStore()
    first.dispatch(markSlotUnread('slot-a'))
    await first.dispatch(switchSlot('slot-a') as never)
    expect(first.getState().dashboard.unreadSlots).not.toContain('slot-a')
    const open = await storeWithOpenChat('slot-a')
    open.dispatch(markSlotUnread('slot-a'))
    await open.dispatch(switchSlot('slot-a') as never)
    expect(open.getState().dashboard.unreadSlots).not.toContain('slot-a')
  })
})
