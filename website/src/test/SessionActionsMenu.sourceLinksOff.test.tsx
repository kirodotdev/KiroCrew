/**
 * The per-session PR and Issue chip switch in the shared session menu: the menu
 * no longer offers turning chips off, but a session already switched off keeps a
 * "Show …" row so its chips can come back. Selecting it writes THAT row's slot
 * (never the active tab's), and a failed write rolls the row back and says so.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { ThemeProvider } from '../hooks/useTheme'
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from '../components/ui/dropdown-menu'

const { setSlotSourceLinksOff, setSlotMuted } = vi.hoisted(() => ({
  setSlotSourceLinksOff: vi.fn(),
  setSlotMuted: vi.fn(),
}))

vi.mock('../api/client', () => ({
  api: {
    slackChannels: vi.fn().mockResolvedValue([]),
    mcpActive: vi.fn().mockResolvedValue([]),
    setSlotColor: vi.fn().mockResolvedValue({}),
    chatFolders: vi.fn().mockResolvedValue([]),
    setSlotMuted,
    setSlotSourceLinksOff,
  },
  ApiError: class ApiError extends Error {},
}))

import SessionActionsMenu from '../components/SessionActionsMenu'
import { store } from '../store'
import { sseSlots, sseSlotPatch, sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { setActiveSlot } from '../store/chatSlice'

const SHOW = 'Show PR and Issue chips on this session'

function renderMenu(off: boolean, connected = true) {
  // useSessionActions reads the app store directly, so drive that store.
  store.dispatch(connected ? sseConnected() : sseDisconnected())
  store.dispatch(sseSlots([
    { key: 'chat-active', title: 'Active', messages: 0, running: false },
    // No chips on the card: the entry must still be there, so a session can be
    // switched off before its first link and switched back on while it has none.
    { key: 'chat-row', title: 'Row', messages: 0, running: false, source_links_off: off },
  ]))
  store.dispatch(setActiveSlot('chat-active'))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const utils = render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <DropdownMenu>
              <DropdownMenuTrigger>menu</DropdownMenuTrigger>
              <DropdownMenuContent>
                <SessionActionsMenu variant="dropdown" slotKey="chat-row" />
              </DropdownMenuContent>
            </DropdownMenu>
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  fireEvent.keyDown(utils.getByText('menu'), { key: 'Enter' })
  const rowOff = () => store.getState().dashboard.slots.find(s => s.key === 'chat-row')?.source_links_off
  return { ...utils, rowOff }
}

describe('SessionActionsMenu per-session chip switch', () => {
  beforeEach(() => { setSlotSourceLinksOff.mockReset(); setSlotMuted.mockReset() })
  // Removed, so no row keeps its last choice over the next test's list.
  afterEach(() => { store.dispatch(sseSlotPatch({ removed: ['chat-active', 'chat-row'] })); store.dispatch(setActiveSlot(null)) })

  it('a session that shows its chips offers no chip row at all', async () => {
    renderMenu(false)
    await screen.findByText('Close session')
    expect(screen.queryByText(SHOW)).toBeNull()
    expect(screen.queryByText(/Don't show PR and Issue chips/)).toBeNull()
  })

  it('a session with its chips off offers Show, which turns them back on for that row', async () => {
    setSlotSourceLinksOff.mockResolvedValue({ ok: true, source_links_off: false, changed: true })
    const { rowOff } = renderMenu(true)
    fireEvent.click(await screen.findByText(SHOW))
    await waitFor(() => expect(setSlotSourceLinksOff).toHaveBeenCalledWith('chat-row', false))
    expect(rowOff()).toBe(false)
    expect(setSlotMuted).not.toHaveBeenCalled()
  })

  it('a failed turn-on rolls the row back and names the turn-on', async () => {
    setSlotSourceLinksOff.mockRejectedValue(new Error('nope'))
    const { rowOff } = renderMenu(true)
    fireEvent.click(await screen.findByText(SHOW))
    await waitFor(() => expect(store.getState().dashboard.slotMuteFlagError?.['source_links_off:chat-row']).toBe('nope'))
    expect(rowOff()).toBe(true)
    expect(store.getState().dashboard.slotMuteFlagError?.['muted:chat-row']).toBeUndefined()
    // Selecting closed the menu; reopen it to read the store-backed notice.
    fireEvent.keyDown(screen.getByText('menu'), { key: 'Enter' })
    expect(await screen.findByText("Couldn't turn on this session's PR and Issue chips")).toBeTruthy()
  })

  it('refuses the write while offline, dimmed and named', async () => {
    const { rowOff } = renderMenu(true, false)
    const row = await screen.findByRole('menuitem', { name: new RegExp(SHOW) })
    expect(row).toHaveAttribute('aria-disabled', 'true')
    expect(row.title).toMatch(/Gateway offline/)
    fireEvent.click(row)
    expect(setSlotSourceLinksOff).not.toHaveBeenCalled()
    expect(rowOff()).toBe(true)
  })
})
