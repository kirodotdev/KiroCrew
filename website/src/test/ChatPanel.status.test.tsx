/**
 * The app SDK ChatPanel's `onStatus` tells the app what the panel's chat shows:
 * `opening` until its session is on screen, `shown` with the `meta.mid` of each
 * transcript row once it is, `failed` with the panel's message, or `gone`. It is
 * called again only when that changes, so a streamed chunk that adds no row is not
 * reported. ChatPage is stubbed; the session switch is scripted.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import { addSlotOptimistic } from '../store/dashboardSlice'
import type { ChatMessage, ChatSlot } from '../types'
import { i18nT } from '../i18n/t'
import ChatPanel, { type ChatPanelStatus } from '../app-sdk/ChatPanel'

// The chat page reports the rows it draws as the real one does, from its committed
// snapshot: the store's list, or the older copy a test pins to stand in for the
// deferred render that trails it.
const pinnedSnapshot = vi.hoisted(() => ({ messages: null as unknown[] | null }))
vi.mock('../pages/ChatPage', async () => {
  const { useAppSelector } = await import('../store')
  const { useReportDrawnTranscript } = await import('../app-sdk/chatPanelTranscriptContext')
  function ChatPageStub() {
    const live = useAppSelector(state => state.chat.messages)
    useReportDrawnTranscript((pinnedSnapshot.messages as typeof live | null) ?? live, true)
    return <div data-testid="chat-page">ChatPage</div>
  }
  return { default: ChatPageStub }
})

// A live session becomes the active slot; a gone one rejects with a 404; a broken one
// rejects with a server error; a held one opens when the test calls its release.
const goneSlots = vi.hoisted(() => new Set<string>())
const brokenSlots = vi.hoisted(() => new Set<string>())
const heldSlots = vi.hoisted(() => new Map<string, () => void>())
const switchSlot = vi.hoisted(() => vi.fn((key: string) => (dispatch: (a: unknown) => void) => {
  if (goneSlots.has(key)) return { unwrap: () => Promise.reject({ status: 404, message: 'not found' }) }
  if (brokenSlots.has(key)) return { unwrap: () => Promise.reject({ status: 502, message: 'gateway down' }) }
  if (heldSlots.has(key)) {
    const held = new Promise<void>(resolve => {
      heldSlots.set(key, () => { dispatch({ type: 'chat/setActiveSlot', payload: key }); resolve() })
    })
    return { unwrap: () => held }
  }
  dispatch({ type: 'chat/setActiveSlot', payload: key })
  return { unwrap: () => Promise.resolve() }
}))
vi.mock('../store/chatSlice', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  switchSlot,
}))

const slot = (key: string) => ({ key, title: key, messages: 0, running: false }) as ChatSlot
const row = (mid: string, content = mid) =>
  ({ role: 'assistant', content, ts: '', meta: { mid } }) as unknown as ChatMessage

function storeWith(...keys: string[]) {
  const store = createTestStore()
  act(() => {
    for (const key of ['zzq-other', ...keys]) store.dispatch(addSlotOptimistic(slot(key)))
    store.dispatch({ type: 'chat/setActiveSlot', payload: 'zzq-other' })
  })
  return store
}

function recorder() {
  const seen: ChatPanelStatus[] = []
  return { seen, onStatus: (s: ChatPanelStatus) => { seen.push(s) } }
}

beforeEach(() => {
  pinnedSnapshot.messages = null
  switchSlot.mockClear()
  goneSlots.clear()
  brokenSlots.clear()
  heldSlots.clear()
})

describe('ChatPanel onStatus', () => {
  it('reports opening, then the row ids the chat shows once its session is on screen', async () => {
    heldSlots.set('zzq-s1', () => {})
    const store = storeWith('zzq-s1')
    const { seen, onStatus } = recorder()
    renderWithProviders(<ChatPanel slotKey="zzq-s1" onStatus={onStatus} />, { store })
    await waitFor(() => expect(seen).toEqual([{ state: 'opening' }]))
    expect(screen.queryByTestId('chat-page')).toBeNull()

    act(() => { store.dispatch({ type: 'chat/replaceMessages', payload: [row('m1'), row('m2')] }) })
    await act(async () => { heldSlots.get('zzq-s1')!() })
    expect(await screen.findByTestId('chat-page')).toBeInTheDocument()
    await waitFor(() => expect(seen.at(-1)).toEqual({ state: 'shown', mids: ['m1', 'm2'] }))
  })

  it('reports again when a row is added, and not for text that adds no row', async () => {
    const store = storeWith('zzq-s2')
    const { seen, onStatus } = recorder()
    act(() => { store.dispatch({ type: 'chat/replaceMessages', payload: [row('m1')] }) })
    renderWithProviders(<ChatPanel slotKey="zzq-s2" onStatus={onStatus} />, { store })
    await waitFor(() => expect(seen.at(-1)).toEqual({ state: 'shown', mids: ['m1'] }))
    const before = seen.length

    // A streamed reply changes the row's text, not the ids.
    act(() => { store.dispatch({ type: 'chat/replaceMessages', payload: [row('m1', 'm1 and more')] }) })
    expect(seen.length).toBe(before)

    act(() => { store.dispatch({ type: 'chat/replaceMessages', payload: [row('m1'), row('m2')] }) })
    await waitFor(() => expect(seen.at(-1)).toEqual({ state: 'shown', mids: ['m1', 'm2'] }))
    expect(seen.length).toBe(before + 1)
  })

  it('reports the ids of the rows the chat drew, not a newer store list', async () => {
    const store = storeWith('zzq-s4')
    const { seen, onStatus } = recorder()
    act(() => { store.dispatch({ type: 'chat/replaceMessages', payload: [row('m1')] }) })
    renderWithProviders(<ChatPanel slotKey="zzq-s4" onStatus={onStatus} />, { store })
    await waitFor(() => expect(seen.at(-1)).toEqual({ state: 'shown', mids: ['m1'] }))

    // The store gains a row the deferred render has not drawn yet: nothing is reported.
    pinnedSnapshot.messages = store.getState().chat.messages
    act(() => { store.dispatch({ type: 'chat/replaceMessages', payload: [row('m1'), row('m2')] }) })
    expect(seen.at(-1)).toEqual({ state: 'shown', mids: ['m1'] })

    // The rows commit: now the new id is reported.
    pinnedSnapshot.messages = null
    act(() => { store.dispatch({ type: 'chat/replaceMessages', payload: [row('m1'), row('m2')] }) })
    await waitFor(() => expect(seen.at(-1)).toEqual({ state: 'shown', mids: ['m1', 'm2'] }))
  })

  it('reports a session that fails to open with the message the panel shows', async () => {
    brokenSlots.add('zzq-broken')
    const { seen, onStatus } = recorder()
    renderWithProviders(<ChatPanel slotKey="zzq-broken" onStatus={onStatus} />, { store: storeWith('zzq-broken') })
    expect(await screen.findByText('gateway down')).toBeInTheDocument()
    await waitFor(() => expect(seen.at(-1)).toEqual({ state: 'failed', error: 'gateway down' }))
  })

  it('reports a session that no longer exists as gone', async () => {
    goneSlots.add('zzq-gone')
    const { seen, onStatus } = recorder()
    renderWithProviders(<ChatPanel slotKey="zzq-gone" onStatus={onStatus} />, { store: storeWith('zzq-gone') })
    expect(await screen.findByText(i18nT('appSdk.chatPanel.session_gone'))).toBeInTheDocument()
    await waitFor(() => expect(seen.at(-1)).toEqual({ state: 'gone' }))
  })

  it('keeps the chat up when the app callback throws', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const onStatus = vi.fn(() => { throw new Error('app bug') })
    renderWithProviders(<ChatPanel slotKey="zzq-s3" onStatus={onStatus} />, { store: storeWith('zzq-s3') })
    expect(await screen.findByTestId('chat-page')).toBeInTheDocument()
    expect(onStatus).toHaveBeenCalled()
    warn.mockRestore()
  })
})
