/**
 * The desktop agent panel's page before anybody has seen it (`useDesktopAgentPanel`, `seen`).
 * The app loads the page hidden, ahead of the first shortcut, so that the field is there for what
 * the person types. Nothing of the person's may change by that: the chat keeps its unread mark,
 * here and on every other device, and the unsent draft stays stored. Both are the panel's once it
 * shows. The chat is opened by the real `useOwnSlotChat` here.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, waitFor } from '@testing-library/react'
import { bridge, endDesktopAgentPageCase, enter, field, fx, mount, panelShown, ready, resetDesktopAgentPageCase, shortcut, SLOT, state, type } from '../../test/desktopAgentPageSetup'
import { createTestStore } from '../../test/helpers'
import { api } from '../../api/client'
import { bindSlotReadSender } from '../../lib/slotReadRelay'
import { addSlotOptimistic, markSlotUnread } from '../../store/dashboardSlice'
import type { ChatSlot } from '../../types'
import { INPUT_MODE_STORAGE_KEY, UNSENT_NEW_CHAT_STORAGE_KEY, UNSENT_WORDS_STORAGE_KEY } from './useDesktopAgentPanel'

/** What this window tells the gateway it has read. */
const read = vi.fn()
/** The gateway's answer as the page opens the chat. */
let history: () => Promise<unknown>

beforeEach(() => {
  resetDesktopAgentPageCase()
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
  fx.opensChat = true
  read.mockReset()
  bindSlotReadSender(slot => { read(slot) })
  history = async () => ({ messages: [], total: 0, running: false, queue: [] })
  vi.spyOn(api, 'chatSlotDetail').mockImplementation(() => history() as never)
})

afterEach(() => {
  bindSlotReadSender(() => {})
  endDesktopAgentPageCase()
})

/** The page as the app loads it hidden. */
async function hiddenPage() {
  bridge.isPanelShown.mockResolvedValue(false)
  const store = createTestStore()
  store.dispatch(addSlotOptimistic({ key: SLOT, messages: 1, running: false } as ChatSlot))
  store.dispatch(markSlotUnread({ slot: SLOT }))
  const view = mount(state('idle'), store)
  await ready()
  // The app has answered, and what the answer does is done.
  await act(async () => { await bridge.isPanelShown.mock.results[0]?.value })
  return { ...view, store, chat: () => store.getState().chat.activeSlot, unread: () => store.getState().dashboard.unreadSlots.includes(SLOT) }
}

describe('desktop agent panel: a page the app loaded hidden', () => {
  it('leaves the chat unread until the panel shows', async () => {
    const page = await hiddenPage()
    expect(page.unread()).toBe(true)
    expect(page.chat()).toBeNull()
    expect(read).not.toHaveBeenCalled()
    act(() => { panelShown() })
    await waitFor(() => expect(read).toHaveBeenCalledWith(SLOT))
    expect(page.chat()).toBe(SLOT)
    expect(page.unread()).toBe(false)
  })

  it('leaves the draft stored until the panel shows, for the page that comes when it went away', async () => {
    localStorage.setItem(UNSENT_WORDS_STORAGE_KEY, 'open Notes')
    localStorage.setItem(UNSENT_NEW_CHAT_STORAGE_KEY, '1')
    const stored = () => [localStorage.getItem(UNSENT_WORDS_STORAGE_KEY), localStorage.getItem(UNSENT_NEW_CHAT_STORAGE_KEY)]
    await hiddenPage()
    // A process that dies tells its page nothing: what is stored now is what the next one finds.
    expect(stored()).toEqual(['open Notes', '1'])
    expect(field().value).toBe('open Notes')
    act(() => { panelShown() })
    await waitFor(() => expect(stored()).toEqual([null, null]))
    expect(field().value).toBe('open Notes')
  })

  it('takes what is typed right after the shortcut, and sends it while its chat still opens', async () => {
    await hiddenPage()
    history = () => new Promise(() => {})
    act(() => { shortcut(); panelShown() })
    await waitFor(() => expect(document.activeElement).toBe(field()))
    type('beach')
    enter()
    await waitFor(() => expect(fx.sendTurn).toHaveBeenCalledTimes(1))
    expect(fx.sendTurn.mock.calls[0][0]).toMatchObject({ slot: SLOT, message: 'beach' })
  })
})

describe('desktop agent panel: a page that comes as the panel shows', () => {
  it.each([
    ['once the app has said so', () => {}],
    ['also when the app cannot answer', () => { bridge.isPanelShown.mockRejectedValue(new Error('gone')) }],
    ['at once in an app from before the question', () => { delete window.desktopAgentAPI?.isPanelShown }],
  ])('opens its chat, %s', async (_when, app) => {
    app()
    const store = createTestStore()
    mount(state('idle'), store)
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(SLOT))
  })
})
