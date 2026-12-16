/* Split view reads the session list the socket already keeps in the store (`dashboard.slots`,
 * driven by the gateway's `slots` frames), as the chat page and the sidebar do. It must not ask the
 * gateway for the whole list again on a timer: each `GET /api/chat/slots?crew=all` is a full slot
 * list pass on the gateway's loop. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, act } from '@testing-library/react'
import SessionGridView from '../components/SessionGridView'
import { renderWithProviders, createConnectedTestStore } from './helpers'
import { api } from '../api/client'
import { sseSlots } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'

vi.mock('../api/client')

vi.mock('../hooks/useWebSocket', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../hooks/useWebSocket')>()
  return { ...actual, emitSlotFocused: vi.fn() }
})

// The pane is a full chat surface of its own with its own tests; this view only hands it props.
vi.mock('../components/ChatPane', () => ({
  default: ({ slotKey }: { slotKey: string }) => <div data-testid={`pane-${slotKey}`} />,
}))

const row = (key: string, title: string) => ({ key, title, messages: 3, running: false, mode: '', pending_approval: false, waiting_for_input: false }) as unknown as ChatSlot
const SLOTS = [row('a', 'Alpha'), row('b', 'Bravo')]

beforeEach(() => {
  localStorage.clear()
  const m = vi.mocked(api)
  m.chatSlots = vi.fn().mockResolvedValue(SLOTS)
  vi.useFakeTimers({ shouldAdvanceTime: true })
})

afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
})

function renderGrid() {
  const store = createConnectedTestStore()
  store.dispatch(sseSlots(SLOTS))
  const utils = renderWithProviders(<SessionGridView onClose={vi.fn()} onCollapse={vi.fn()} seedSlot="a" />, { store })
  return { store, ...utils }
}

describe('SessionGridView slot list', () => {
  it('asks the gateway for no slot list while it stays open for a minute', async () => {
    renderGrid()
    await screen.findByText('Bravo')
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(vi.mocked(api).chatSlots).not.toHaveBeenCalled()
  })

  it('offers the listed sessions in its picker', async () => {
    renderGrid()
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(await screen.findByText('Bravo')).toBeTruthy()
  })

  it('shows a session a socket frame adds, with no read of the list', async () => {
    const { store } = renderGrid()
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    await screen.findByText('Bravo')
    await act(async () => { store.dispatch(sseSlots([...SLOTS, row('c', 'Charlie')])) })
    expect(await screen.findByText('Charlie')).toBeTruthy()
    expect(vi.mocked(api).chatSlots).not.toHaveBeenCalled()
  })
})
