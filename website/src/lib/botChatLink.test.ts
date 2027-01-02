/** A Copy link to a message in a Bot's chat opens that chat on the Bots page
 *  (#63176): the chat page lists no Bot's chat. */
import { describe, it, expect, vi } from 'vitest'
import { act } from '@testing-library/react'
import { botChatPath, useBotChatLinkRedirect } from './botChatLink'
import { renderHookWithProviders } from '../test/helpers'
import { sseSlots } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'

const navigate = vi.hoisted(() => vi.fn())
vi.mock('react-router-dom', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router-dom')>()),
  useNavigate: () => navigate,
}))
const jumps = vi.hoisted(() => [] as unknown[])
vi.mock('./pendingMessageJump', () => ({ requestMessageJump: (j: unknown) => { jumps.push(j) } }))

const rows = [
  { key: 'member-nova-sky', mode: 'member', agent: 'nova sky' },
  { key: 'dashboard_abc', mode: 'chat', agent: 'kirocrew' },
]

describe('botChatPath', () => {
  it("names the Bots page for a Bot's chat", () => {
    expect(botChatPath(rows, 'member-nova-sky')).toBe('/members?member=nova%20sky')
  })
  it('leaves an ordinary chat and an unknown chat on the chat page', () => {
    expect(botChatPath(rows, 'dashboard_abc')).toBeNull()
    expect(botChatPath(rows, 'member-gone')).toBeNull()
  })
})

describe('useBotChatLinkRedirect', () => {
  const link = new URLSearchParams('sid=member-nova-sky&msg=2026-12-30T18:01:00Z&mid=m-1')
  const listBot = () => sseSlots(rows as unknown as ChatSlot[])

  it("opens the Bot's chat at the message once the chat list names it", () => {
    navigate.mockClear(); jumps.length = 0
    const { store } = renderHookWithProviders(() => useBotChatLinkRedirect(link, false, null))
    expect(navigate).not.toHaveBeenCalled()
    act(() => { store.dispatch(listBot()) })
    expect(jumps).toEqual([{ slotKey: 'member-nova-sky', ts: '2026-12-30T18:01:00Z', mid: 'm-1' }])
    expect(navigate).toHaveBeenCalledWith('/members?member=nova%20sky', { replace: true })
  })

  it("follows a Bot link opened inside the app while the chat page is already open", () => {
    navigate.mockClear(); jumps.length = 0
    let search = new URLSearchParams('sid=dashboard_abc')
    const { store, rerender } = renderHookWithProviders(() => useBotChatLinkRedirect(search, false, 'dashboard_abc'))
    act(() => { store.dispatch(listBot()) })
    expect(navigate).not.toHaveBeenCalled()
    search = link
    rerender()
    expect(jumps).toEqual([{ slotKey: 'member-nova-sky', ts: '2026-12-30T18:01:00Z', mid: 'm-1' }])
    expect(navigate).toHaveBeenCalledWith('/members?member=nova%20sky', { replace: true })
  })

  it('stays put once the reader opened another chat before the list named the Bot', () => {
    navigate.mockClear(); jumps.length = 0
    let active: string | null = null
    const { store, rerender } = renderHookWithProviders(() => useBotChatLinkRedirect(link, false, active))
    active = 'dashboard_abc'
    rerender()
    act(() => { store.dispatch(listBot()) })
    expect(navigate).not.toHaveBeenCalled()
    expect(jumps).toEqual([])
  })
})
