/**
 * #52479: while the page's first socket is still opening, the top bar says
 * "Connecting to the gateway…", so the chat page's dimmed controls and the create
 * refusal say the same instead of "Gateway offline". They stay refused until the
 * socket opens; a first socket that fails, and any later drop, read as before.
 * A session row is live meanwhile, because a chat is read over HTTP.
 */
import { describe, it, expect, vi, beforeEach, afterAll } from 'vitest'
import { render, screen, fireEvent, act, waitFor, within, cleanup } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import dashboardReducer, { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { ThemeProvider } from '../hooks/useTheme'
import { i18next } from '../i18n/all'
import en from '../i18n/locales/en.manual.json'
import ja from '../i18n/locales/ja.json'
import type { ChatFolder, ChatHistoryItem, ChatSlot } from '../types'
import type { RootState } from '../store'

const chatSlotDetail = vi.hoisted(() => vi.fn())
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({ chatSlotDetail } as Record<string, unknown>, {
    get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue([])),
  }),
}))

// Counts every render's store read of the first-socket flag.
const flagReads = vi.hoisted(() => ({ n: 0 }))
vi.mock('../hooks/useConnected', async (orig) => {
  const real = await orig<typeof import('../hooks/useConnected')>()
  return { ...real, useGatewayConnecting: () => { flagReads.n++; return real.useGatewayConnecting() } }
})

import ChatSidebar from '../pages/ChatSidebar'

const CONNECTING = en.app.gateway_connecting
const OFFLINE_CREATE = 'Gateway offline — reconnect to create sessions'
const OFFLINE_SWITCH = 'Gateway offline — reconnect to switch sessions'
const folders = [{ id: 'f1', name: 'Drafts', order: 0, collapsed: true } as ChatFolder]
const slots = [{ key: 's1', title: 'Session 1', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z' } as ChatSlot]
const history = [{ key: 'h1', title: 'History 1', last_ts: '2026-01-01T00:00:00Z' } as unknown as ChatHistoryItem]

/** The dashboard as the page boots it: `connected: false`, first socket pending. */
function renderSidebar(sessions = slots) {
  const booted = dashboardReducer(undefined, { type: '@@test/init' })
  expect(booted.firstSocketPending).toBe(true)
  const store = createTestStore({
    dashboard: { ...booted, slots: sessions, slotsLoaded: true } as RootState['dashboard'],
    chat: { ...createTestStore().getState().chat, history },
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, refetchOnMount: false } } })
  qc.setQueryData(['chat-folders'], folders)
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar slots={sessions} activeSlot={null} unreadSlots={[]} history={history} historyHasMore={false} defaultAgent={'default'} installedAgents={[]} />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return store
}

const newChat = (name: string) => screen.getByLabelText(name, { selector: 'button' })
const rowOf = (title: string) => screen.getByText(title).closest('[data-session-row]') as HTMLElement
const notice = () => screen.getByTestId('folder-action-offline').textContent
/** The open menu holding reason row `id`: the title of each refused row in it, and the reason. */
function refusals(id: string) {
  const reason = screen.getByTestId(id)
  const rows = within(reason.closest('[role="menu"]') as HTMLElement).getAllByRole('menuitem').filter(r => r.getAttribute('aria-disabled') === 'true')
  return { titles: rows.map(r => r.getAttribute('title')), reason: reason.textContent }
}

/** The first socket failing, and a later drop: both are outages, worded as today. */
const OUTAGES: [string, ReturnType<typeof sseDisconnected | typeof sseConnected>[]][] = [
  ['the first socket fails', [sseDisconnected()]],
  ['a later drop', [sseConnected(), sseDisconnected()]],
]

beforeEach(() => { localStorage.setItem('mc-session-stale-collapse-ms', '0'); chatSlotDetail.mockReset().mockResolvedValue({ messages: [] }) })
afterAll(async () => { await i18next.changeLanguage('en') })

describe('ChatSidebar – while the first socket opens (#52479)', () => {
  it('New chat keeps its name, is described as connecting, and still refuses', () => {
    renderSidebar()
    const button = newChat('New chat session')
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).toHaveAccessibleDescription(CONNECTING)
    fireEvent.click(button)
    expect(notice()).toContain(CONNECTING)
    expect(notice()).not.toContain('offline')
  })

  it('the folder, history and create-menu controls say the same', () => {
    renderSidebar()
    const plus = screen.getByTestId('folder-new-chat-f1')
    expect(plus).toHaveAccessibleName('New chat in Drafts')
    expect(plus).toHaveAttribute('title', CONNECTING)
    fireEvent.click(screen.getByRole('button', { name: /^older sessions$/i }))
    expect(screen.getByText('History 1').closest('[aria-disabled]')).toHaveAttribute('title', CONNECTING)
    // Synchronous: Radix tears the menu down on the first macrotask in jsdom.
    fireEvent.keyDown(screen.getByLabelText('More create options'), { key: 'Enter' })
    expect(screen.getByTestId('new-folder')).toHaveAccessibleName('New folder')
    expect(screen.getByTestId('new-folder')).toHaveAttribute('title', CONNECTING)
    const create = refusals('new-menu-offline-reason')
    expect(create.titles.length).toBeGreaterThan(1)
    expect(new Set([...create.titles, create.reason])).toEqual(new Set([CONNECTING]))
  })

  it('a session row opens its chat', async () => {
    const store = renderSidebar()
    const row = rowOf('Session 1')
    expect(row).toHaveAttribute('aria-disabled', 'false')
    expect(row).not.toHaveAttribute('title')
    fireEvent.click(row)
    expect(store.getState().chat.activeSlot).toBe('s1')
    expect(chatSlotDetail.mock.calls[0][0]).toBe('s1')
    fireEvent.keyDown(row, { key: 'Enter' })
    expect(chatSlotDetail).toHaveBeenCalledTimes(2)
  })

  it.each(OUTAGES)('after %s a session row refuses', (_, actions) => {
    const store = renderSidebar()
    act(() => { for (const a of actions) store.dispatch(a) })
    const row = rowOf('Session 1')
    expect(row).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(row)
    fireEvent.keyDown(row, { key: 'Enter' })
    expect(store.getState().chat.activeSlot).toBeNull()
    expect(chatSlotDetail).not.toHaveBeenCalled()
  })

  it('a folder menu, its Move and Recently closed rows included, says the same (#53269)', () => {
    renderSidebar()
    fireEvent.keyDown(screen.getByTestId('folder-menu-f1'), { key: 'Enter' })
    expect(screen.getByTestId('folder-rename-f1')).toHaveAccessibleName('Rename')
    expect(screen.getByRole('menuitem', { name: 'Move folder to' })).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByRole('menuitem', { name: en.pages.chatSidebar.recently_closed })).toHaveAttribute('aria-disabled', 'true')
    const folder = refusals('folder-offline-reason')
    expect(folder.titles.length).toBeGreaterThan(2)
    expect(new Set([...folder.titles, folder.reason])).toEqual(new Set([CONNECTING]))
  })

  it('a session menu, its submenu rows and colour swatches included, says the same (#53269)', () => {
    renderSidebar()
    const row = screen.getByText('Session 1').closest('[data-session-row]') as HTMLElement
    fireEvent.keyDown(within(row).getByLabelText('More options'), { key: 'Enter' })
    expect(screen.getByRole('menuitem', { name: 'Pin' })).toHaveAttribute('title', CONNECTING)
    expect(screen.getByRole('menuitem', { name: 'Move to folder…' })).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByTestId('session-turn-limit-submenu')).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByRole('button', { name: 'No color' })).toHaveAttribute('title', CONNECTING)
    const session = refusals('menu-offline-reason')
    expect(session.titles.length).toBeGreaterThan(2)
    expect(new Set([...session.titles, session.reason])).toEqual(new Set([CONNECTING]))
  })

  it('a session rename refused while connecting says the same', async () => {
    renderSidebar()
    fireEvent.doubleClick(screen.getByTitle('Session 1'), { detail: 2 })
    await waitFor(() => expect(screen.getByTestId('session-rename-offline-s1').textContent).toBe(CONNECTING))
  })

  it('once it opens they are live as before, and a connecting refusal retires', async () => {
    const store = renderSidebar()
    fireEvent.click(newChat('New chat session'))
    act(() => { store.dispatch(sseConnected()) })
    await waitFor(() => expect(screen.queryByTestId('folder-action-offline')).toBeNull())
    const button = newChat('New chat session')
    expect(button).not.toHaveAttribute('aria-disabled')
    expect(button).toHaveAttribute('title', 'New chat')
    expect(screen.getByTestId('folder-new-chat-f1')).toHaveAttribute('title', 'New chat in Drafts')
  })

  it.each(OUTAGES)('after %s the offline wording is exactly as today', (_, actions) => {
    const store = renderSidebar()
    act(() => { for (const a of actions) store.dispatch(a) })
    const button = newChat('New chat session disabled — gateway offline')
    expect(button).toHaveAttribute('title', OFFLINE_CREATE)
    expect(screen.getByTestId('folder-new-chat-f1')).toHaveAttribute('aria-label', 'New chat in Drafts disabled — gateway offline')
    // The row is memoized and a failed first socket leaves `connected` false, so
    // only the flag in the row shell can repaint it.
    expect(screen.getByText('Session 1').closest('[data-slot-key]')!.querySelector('.session-row')).toHaveAttribute('title', OFFLINE_SWITCH)
    fireEvent.click(button)
    expect(notice()).toContain(OFFLINE_CREATE)
  })

  it.each(OUTAGES)('after %s the session menu reads exactly as today', (_, actions) => {
    const store = renderSidebar()
    act(() => { for (const a of actions) store.dispatch(a) })
    const row = screen.getByText('Session 1').closest('[data-session-row]') as HTMLElement
    fireEvent.keyDown(within(row).getByLabelText('More options'), { key: 'Enter' })
    expect(screen.getByRole('menuitem', { name: 'Pin disabled — gateway offline' })).toHaveAttribute('title', 'Gateway offline — reconnect to change pinning')
    const session = refusals('menu-offline-reason')
    expect(session.titles.filter(t => !t?.startsWith('Gateway offline — reconnect to '))).toEqual([])
    expect(session.reason).toBe(en.utils.offline.menu_reason)
  })

  it.each(OUTAGES)('after %s the folder menu reads exactly as today', (_, actions) => {
    const store = renderSidebar()
    act(() => { for (const a of actions) store.dispatch(a) })
    fireEvent.keyDown(screen.getByTestId('folder-menu-f1'), { key: 'Enter' })
    const folder = refusals('folder-offline-reason')
    expect(folder.titles).toEqual(expect.arrayContaining(['Gateway offline — reconnect to rename folders', 'Gateway offline — reconnect to move folders', 'Gateway offline — reconnect to resume sessions']))
    expect(folder.titles.filter(t => !t?.startsWith('Gateway offline — reconnect to '))).toEqual([])
    expect(folder.reason).toBe(en.utils.offline.menu_reason)
  })

  it('session rows take the flag from the sidebar, so more rows add no store read of it', () => {
    // A store read runs again on every dispatch, so one per row costs a selector call per row per dispatch.
    const sessions = (n: number) => Array.from({ length: n }, (_, i) => ({ ...slots[0], key: `s${i + 1}`, title: `Session ${i + 1}` }))
    flagReads.n = 0
    renderSidebar(sessions(1))
    const oneRow = flagReads.n
    expect(oneRow).toBeGreaterThan(0)
    cleanup()
    flagReads.n = 0
    renderSidebar(sessions(4))
    for (let i = 1; i <= 4; i++) {
      expect(rowOf(`Session ${i}`)).toHaveAttribute('aria-disabled', 'false')
    }
    expect(flagReads.n).toBe(oneRow)
  })

  it('a refusal shown while connecting reads as the outage once the first socket fails', () => {
    const store = renderSidebar()
    fireEvent.click(newChat('New chat session'))
    expect(notice()).toContain(CONNECTING)
    act(() => { store.dispatch(sseDisconnected()) })
    expect(notice()).toContain(OFFLINE_CREATE)
  })

  it('a non-English locale renders its own catalog entry', async () => {
    await i18next.changeLanguage('ja')
    renderSidebar()
    const button = newChat(ja.pages.chatSidebar.new_chat_session)
    expect(button).toHaveAccessibleDescription(ja.app.gateway_connecting)
    fireEvent.click(button)
    expect(notice()).toContain(ja.app.gateway_connecting)
  })
})
