/**
 * useReplyUnreadMark: the chat page's view of its one reply marked unread, and
 * the toggle a reply's Mark as unread / Mark as read entry calls.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'

vi.mock('../api/client')

import { store } from '../store'
import { markSlotRead } from '../store/dashboardSlice'
import { isMarkedReply, useReplyUnreadMark } from '../pages/chat/page/replyUnreadMark'

const SLOT = 'reply-mark-slot'
const wrapper = ({ children }: { children: ReactNode }) => <Provider store={store}>{children}</Provider>
const mount = (slot: string | null = SLOT) => renderHook(() => useReplyUnreadMark(slot), { wrapper })
const dashboard = () => store.getState().dashboard

describe('useReplyUnreadMark', () => {
  beforeEach(() => {
    sessionStorage.clear()
    store.dispatch(markSlotRead(SLOT))
  })

  it('marks a reply unread, then moves the mark to another reply', () => {
    const hook = mount()
    expect(hook.result.current.markedReply).toBeUndefined()
    act(() => hook.result.current.toggleUnreadReply('t1', 'm-1'))
    expect(hook.result.current.markedReply).toEqual({ ts: 't1', mid: 'm-1' })
    expect(dashboard().unreadSlots).toContain(SLOT)
    act(() => hook.result.current.toggleUnreadReply('t2', 'm-2'))
    expect(hook.result.current.markedReply).toEqual({ ts: 't2', mid: 'm-2' })
  })

  it('reads the chat when the toggle is called on the marked reply', () => {
    const hook = mount()
    act(() => hook.result.current.toggleUnreadReply('t1', 'm-1'))
    act(() => hook.result.current.toggleUnreadReply('t1', 'm-1'))
    expect(hook.result.current.markedReply).toBeUndefined()
    expect(dashboard().unreadSlots).not.toContain(SLOT)
    expect(dashboard().unreadFrom[SLOT]).toBeUndefined()
  })

  it('does nothing with no chat open', () => {
    const hook = mount(null)
    act(() => hook.result.current.toggleUnreadReply('t1', 'm-1'))
    expect(hook.result.current.markedReply).toBeUndefined()
    expect(Object.keys(dashboard().unreadFrom)).toEqual([])
  })
})

describe('isMarkedReply', () => {
  it('goes by mid when both sides have one, else by ts', () => {
    expect(isMarkedReply(undefined, 't1', 'm-1')).toBe(false)
    expect(isMarkedReply({ ts: 't1', mid: 'm-1' }, 't1', 'm-1')).toBe(true)
    expect(isMarkedReply({ ts: 't1', mid: 'm-1' }, 't1', 'm-2')).toBe(false)
    expect(isMarkedReply({ ts: 't1' }, 't1', 'm-2')).toBe(true)
    expect(isMarkedReply({ ts: 't1', mid: 'm-1' }, 't1', undefined)).toBe(true)
    expect(isMarkedReply({ ts: 't1' }, 't2', undefined)).toBe(false)
  })
})
