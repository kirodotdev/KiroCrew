/**
 * Opening a chat whose reply was marked unread asks the chat page to land on
 * that reply, and is the read that clears the mark.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'
import { renderHook } from '@testing-library/react'

import { api } from '../api/client'
import chatReducer, { createSlot, isBootChat, primeBootChat, setActiveSlot, switchSlot } from '../store/chatSlice'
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
const MARK = { slot: 'slot-a', ts: '2026-12-14T09:00:00+00:00', mid: 'm-2' }
type Store = ReturnType<typeof makeStore>
const expectKept = (store: Store) => {
  expect(pendingJump()).toBeNull()
  expect(store.getState().dashboard.unreadFrom['slot-a']).toEqual({ ts: MARK.ts, mid: MARK.mid })
  expect(store.getState().dashboard.unreadSlots).toContain('slot-a')
}
const expectRead = (store: Store) => {
  expect(pendingJump()).toEqual({ slotKey: 'slot-a', ts: MARK.ts, mid: MARK.mid })
  expect(store.getState().dashboard.unreadFrom['slot-a']).toBeUndefined()
  expect(store.getState().dashboard.unreadSlots).not.toContain('slot-a')
}

describe('switchSlot on a chat with a reply marked unread', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    clearMessageJump(null)
    ;(api.chatSlotDetail as ReturnType<typeof vi.fn>).mockReset().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] })
    ;(api.createChatSlot as ReturnType<typeof vi.fn>).mockReset().mockResolvedValue({ key: 'slot-n', agent: '', title: 'n' })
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

  it.each([
    ['a reload', '?sid=slot-a', 'reload'],
    ['a Back or Forward into the app from another document', '?sid=slot-a', 'back_forward'],
    ['a reload of an older `?slot=` address', '?slot=slot-a', 'reload'],
  ])('keeps the mark when the document puts its chat back: %s', async (_name, search, arrival) => {
    primeBootChat(search, arrival)
    const store = makeStore()
    store.dispatch(markSlotUnreadFrom(MARK))
    await store.dispatch(switchSlot('slot-a') as never)
    expectKept(store)
  })

  it('keeps the mark when the first open of a reloaded chat fails and is tried again', async () => {
    primeBootChat('?sid=slot-a', 'reload')
    const store = makeStore()
    store.dispatch(markSlotUnreadFrom(MARK))
    ;(api.chatSlotDetail as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('offline'))
    await store.dispatch(switchSlot('slot-a') as never)
    await store.dispatch(switchSlot('slot-a') as never)
    expectKept(store)
  })

  it.each([
    ['a load on a page with no chat (Settings), then the palette or a sidebar click', '', 'reload', { gesture: true }],
    ['that load, then a notification', '', 'reload', { gesture: true, announceOnMissing: true }],
    ['that load, then an in-app link or a forwarded open', '', 'navigate', { pick: true, announceOnMissing: true }],
    ['that load, then the page opening the chat itself', '', 'reload', {}],
    ['that load, then the chat page\'s own first pick', '', 'reload', { automatic: true }],
    ['a followed link or typed address naming the chat', '?sid=slot-a', 'navigate', {}],
    ['an arrival the platform does not name', '?sid=slot-a', '', {}],
    ['a reload on another chat, then a link to this one', '?sid=slot-b', 'reload', { pick: true }],
    ['a reload on this chat, opened by the reader before the page put it back', '?sid=slot-a', 'reload', { gesture: true }],
  ])('reads the mark when the first open of a load is a return: %s', async (_name, search, arrival, how) => {
    primeBootChat(search, arrival)
    const store = makeStore()
    store.dispatch(markSlotUnreadFrom(MARK))
    await store.dispatch(switchSlot({ key: 'slot-a', ...how }) as never)
    expectRead(store)
  })

  it('reads the mark once the reader has been to another chat after a reload, by a click or by Back', async () => {
    primeBootChat('?sid=slot-a', 'reload')
    const store = makeStore()
    store.dispatch(markSlotUnreadFrom(MARK))
    await store.dispatch(switchSlot('slot-a') as never)
    await store.dispatch(switchSlot({ key: 'slot-b', gesture: true }) as never)
    // An in-app Back is the chat page's plain switch to the address's chat.
    await store.dispatch(switchSlot('slot-a') as never)
    expectRead(store)
  })

  it.each([
    ['a new chat, which is created and shown without a switch', (store: Store) => store.dispatch(createSlot({ mode: '' }) as never)],
    ['the chat view being cleared', async (store: Store) => { store.dispatch(setActiveSlot(null)) }],
  ])('reads the mark on a return after a reload when the reader left by %s', async (_name, leave) => {
    primeBootChat('?sid=slot-a', 'reload')
    const store = makeStore()
    await store.dispatch(switchSlot('slot-a') as never)
    store.dispatch(markSlotUnreadFrom(MARK))
    await leave(store)
    expect(store.getState().chat.activeSlot).not.toBe('slot-a')
    // Back, or closing the new chat's tab: the chat page's plain switch.
    await store.dispatch(switchSlot('slot-a') as never)
    expectRead(store)
  })

  it('reads the mark when a new chat came before the reloaded chat was put back', async () => {
    primeBootChat('?sid=slot-a', 'reload')
    const store = makeStore()
    store.dispatch(markSlotUnreadFrom(MARK))
    await store.dispatch(createSlot({ mode: '' }) as never)
    expect(store.getState().chat.activeSlot).toBe('slot-n')
    await store.dispatch(switchSlot('slot-a') as never)
    expectRead(store)
  })

  it('ends the put-back with the first open of another chat', async () => {
    primeBootChat('?sid=slot-a', 'reload')
    expect(isBootChat('slot-b')).toBe(false)
    expect(isBootChat('slot-a')).toBe(false)
  })

  it('ends the put-back once an open has loaded', async () => {
    primeBootChat('?sid=slot-a', 'reload')
    await makeStore().dispatch(switchSlot('slot-a') as never)
    expect(isBootChat('slot-a')).toBe(false)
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
