/**
 * A colour that was just clicked stays while the socket still brings what the gateway wrote
 * before it took the click: a difference (`slots_diff`), a full list, or one changed row.
 *
 * The page is the real chain: the swatch, its request, the socket hook and the store. What
 * the store does with each value is in `store/dashboard/slotPicks.test.ts`.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { store } from '../store'
import { sseSlotPatch } from '../store/dashboardSlice'
import { PICK_MAX_MS } from '../store/dashboard/slotPicks'
import SessionColorSwatches from '../components/SessionColorSwatches'
import { useWebSocket } from '../hooks/useWebSocket'

const { setSlotColor } = vi.hoisted(() => ({ setSlotColor: vi.fn() }))
vi.mock('../api/client', () => ({
  api: {
    setSlotColor,
    chatSlots: vi.fn().mockReturnValue(new Promise(() => {})),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
  },
}))
// The palette reads the theme's CSS variables; three fixed colours stand in for it.
vi.mock('../hooks/useSessionPalette', () => ({ useSessionPalette: () => ({ paletteColors: ['#ff0000', '#00ff00', '#0000ff'] }) }))

class MockWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  static last: MockWebSocket
  readyState = MockWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send = vi.fn()
  close = vi.fn()
  constructor(public url: string) { MockWebSocket.last = this }
}

const CHAT = 'slot-a'
const rowOf = (color_index: number | null, messages = 1) =>
  ({ key: CHAT, title: 'A', messages, running: false, color_index, color_hex: null })
const other = { key: 'slot-b', title: 'B', messages: 0, running: false }
const envelope = { yolo: false, channelTrusted: false, folders: [], foldersGeneration: 1, governanceGeneration: 1, gitlabHostsGeneration: 1 }

/** The frames that can bring the row, each numbered after the one before it. */
let seq = 0
const FRAMES = {
  'a difference': (row: object) => ({ type: 'slots_diff', data: { base: seq, seq: ++seq, rows: [{ key: CHAT, row }], removed: [], envelope: {} } }),
  'a full list': (row: object) => ({ type: 'slots', data: [row, other], ...envelope, slotsSeq: ++seq }),
  'one changed row': (row: object) => ({ type: 'slot_patch', data: { slots: [row] } }),
}
const receive = (frame: object) => act(() => {
  MockWebSocket.last.onmessage?.(new MessageEvent('message', { data: JSON.stringify(frame) }))
})
const shown = () => store.getState().dashboard.slots.find(slot => slot.key === CHAT)?.color_index

function Page() {
  useWebSocket()
  return <SessionColorSwatches slotKey={CHAT} colorIndex={2} />
}

describe('useWebSocket and a colour that was just clicked', () => {
  let answer: (value: object) => void

  beforeEach(async () => {
    vi.useFakeTimers()
    vi.stubGlobal('WebSocket', MockWebSocket)
    seq = 0
    setSlotColor.mockReset().mockImplementation(() => new Promise(resolve => { answer = resolve }))
    // The store outlives a test, and a chat that stays keeps what an earlier test set for it.
    store.dispatch(sseSlotPatch({ removed: [CHAT] }))
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Provider store={store}><Page /></Provider>
      </QueryClientProvider>,
    )
    act(() => {
      MockWebSocket.last.readyState = MockWebSocket.OPEN
      MockWebSocket.last.onopen?.(new Event('open'))
    })
    receive(FRAMES['a full list'](rowOf(2)))
    // The second colour of the palette.
    await act(async () => { fireEvent.click(screen.getAllByRole('button')[2]) })
    expect(setSlotColor).toHaveBeenCalledWith(CHAT, 1)
    expect(shown()).toBe(1)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it.each(Object.entries(FRAMES))('stays when %s from before it arrives, before and after the answer', async (_name, frame) => {
    receive(frame(rowOf(2, 2)))
    expect(shown()).toBe(1)
    await act(async () => { answer({ ok: true, color_index: 1 }) })
    receive(frame(rowOf(2, 3)))
    expect(shown()).toBe(1)
    // The rest of that frame is on the row.
    expect(store.getState().dashboard.slots.find(slot => slot.key === CHAT)?.messages).toBe(3)
    receive(frame(rowOf(1, 3)))
    expect(shown()).toBe(1)
    // Another window picks the old colour again.
    receive(frame(rowOf(2, 3)))
    expect(shown()).toBe(2)
  })

  it('stays while differences of other chats hand its row on, and gives way with one of them once the time is over', async () => {
    const elsewhere = () => ({ type: 'slots_diff', data: { base: seq, seq: ++seq, rows: [{ key: other.key, row: { ...other, messages: seq } }], removed: [], envelope: {} } })
    await act(async () => { answer({ ok: true, color_index: 1 }) })
    receive(elsewhere())
    receive(elsewhere())
    expect(shown()).toBe(1)
    // The frame comes first: the browser runs the timer of a hidden page late.
    vi.setSystemTime(Date.now() + PICK_MAX_MS)
    receive(elsewhere())
    expect(shown()).toBe(2)
  })

  it.each(Object.entries(FRAMES))('gives way to another window\'s colour in %s after the answer', async (_name, frame) => {
    await act(async () => { answer({ ok: true, color_index: 1 }) })
    receive(frame(rowOf(0)))
    expect(shown()).toBe(0)
  })

  it.each([
    ['another colour', 0],
    ['the colour from before the click', 2],
  ])('ends on %s that came before the answer when no frame follows', async (_name, colour) => {
    receive(FRAMES['a difference'](rowOf(colour)))
    act(() => { vi.advanceTimersByTime(1_000) })
    await act(async () => { answer({ ok: true, color_index: 1 }) })
    act(() => { vi.advanceTimersByTime(PICK_MAX_MS - 1) })
    expect(shown()).toBe(1)
    act(() => { vi.advanceTimersByTime(1) })
    expect(shown()).toBe(colour)
  })

  it.each(Object.entries(FRAMES))('gives way to %s after a while, with no frame after it', async (_name, frame) => {
    await act(async () => { answer({ ok: true, color_index: 1 }) })
    receive(frame(rowOf(2)))
    act(() => { vi.advanceTimersByTime(PICK_MAX_MS - 1) })
    expect(shown()).toBe(1)
    act(() => { vi.advanceTimersByTime(1) })
    expect(shown()).toBe(2)
  })
})
