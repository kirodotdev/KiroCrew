/**
 * When the decision cards list is read, against a fake gateway that registers a socket
 * only when it sends that socket's first frame. The rule under test: the list is read
 * only after the gateway registered the socket, so a card opened at any moment reaches
 * the tab, through the read or through a frame. One test per moment a card can open.
 */
import { renderHook, act } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createTestStore } from './helpers'

vi.mock('../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../api/apiError')>('../api/apiError')).ApiError,
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
  },
}))

interface Card { card_id: string; open_id: string; slot: string; owner_kind: string; owner_name: string; kind: string; title: string; subtitle: string; answers: Array<{ id: string; label: string; send: string }>; has_later: boolean; later_send: string }

/** The gateway's list. A read answers the list as it was when the read was sent. */
const gateway = vi.hoisted(() => ({ epoch: 1, seq: 1, cards: [] as unknown[] }))
const reads = vi.hoisted(() => [] as Array<{ signal?: AbortSignal; answer: () => void }>)
vi.mock('../api/apiTransport', async (importOriginal) => {
  const real = await importOriginal<typeof import('../api/apiTransport')>()
  const read = (url: string, signal?: AbortSignal): Promise<Response> => {
    if (url !== '/api/decision-cards') return new Promise<Response>(() => {})
    const body = JSON.stringify({ epoch: gateway.epoch, seq: gateway.seq, cards: [...gateway.cards] })
    return new Promise<Response>(resolve => { reads.push({ signal, answer: () => resolve(new Response(body)) }) })
  }
  return {
    ...real,
    apiTransport: {
      ...real.apiTransport,
      get: (url: string) => read(url),
      getWithSignal: (url: string, signal: AbortSignal) => read(url, signal),
      j: (r: Response) => r.json(),
    },
  }
})
const preview = vi.hoisted(() => ({ on: true }))
vi.mock('../hooks/usePreviewFlag', () => ({ usePreviewFlag: () => preview.on }))
vi.mock('../hooks/usePreviewFlagServerSync', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/usePreviewFlagServerSync')>()),
  whenPreviewFlagSaved: () => Promise.resolve(),
}))

import { useWebSocket } from '../hooks/useWebSocket'
import { useDecisionCards } from '../decisionCards/useDecisionCards'

const WS_INSTANCES: MockWebSocket[] = []
class MockWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  readyState = MockWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send = vi.fn()
  close = vi.fn()
  constructor() { WS_INSTANCES.push(this) }
  simulateOpen() { this.readyState = MockWebSocket.OPEN; this.onopen?.(new Event('open')) }
  simulateMessage(data: object) { this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) })) }
  simulateClose() { this.readyState = 3; this.onclose?.(new CloseEvent('close')) }
}

function card(n: number): Card {
  return {
    card_id: String(n).repeat(32), open_id: `open-${n}`, slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada',
    kind: 'choose', title: `Card ${n}`, subtitle: '', answers: [{ id: 'a', label: 'Go', send: 'Go' }],
    has_later: false, later_send: '',
  }
}
/** A Bot opens a card: the gateway's list moves on. Returns the frame a registered socket gets. */
function openCard(n: number): object {
  gateway.seq += 1
  gateway.cards.push(card(n))
  return { type: 'decision_cards_changed', data: { epoch: gateway.epoch, seq: gateway.seq, cards: [...gateway.cards] } }
}
const SNAPSHOT = { type: 'slots', data: [] }

const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(0) })
const answerAll = async () => {
  for (const r of reads.splice(0)) if (!r.signal?.aborted) r.answer()
  await settle()
}

function mount() {
  const store = createTestStore()
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(Provider, { store }, createElement(QueryClientProvider, { client: qc }, children))
  const { result } = renderHook(() => { useWebSocket(); return useDecisionCards() }, { wrapper })
  return { titles: () => result.current.cards.map(c => c.title) }
}

describe('the decision cards list is read after the gateway registers the socket', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    WS_INSTANCES.length = 0
    reads.length = 0
    gateway.epoch = 1
    gateway.seq = 1
    gateway.cards = []
    preview.on = true
    vi.stubGlobal('WebSocket', MockWebSocket)
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('a card opened before the mount read is in that read', async () => {
    openCard(1)
    const tray = mount()
    await settle()
    await answerAll()
    expect(tray.titles()).toEqual(['Card 1'])
  })

  it('a card opened after the socket opened, before it was registered, is in the read its first frame starts', async () => {
    const tray = mount()
    await settle()
    await answerAll()
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    await settle()
    // The handshake is done but the gateway has not registered this socket: the card's
    // frame goes to no socket of this tab, so only a read sent after this can carry it.
    openCard(1)
    act(() => { ws.simulateMessage(SNAPSHOT) })
    await settle()
    await answerAll()
    expect(tray.titles()).toEqual(['Card 1'])
  })

  it('a card opened after registration, before the read, arrives in the frame held behind the snapshot', async () => {
    const tray = mount()
    await settle()
    await answerAll()
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    const held = openCard(1)
    act(() => {
      ws.simulateMessage(SNAPSHOT)
      ws.simulateMessage(held)
    })
    await settle()
    expect(tray.titles()).toEqual(['Card 1'])
    await answerAll()
    expect(tray.titles()).toEqual(['Card 1'])
  })

  it('a card opened while the read is out arrives in a frame, and the older read does not hide it', async () => {
    const tray = mount()
    await settle()
    await answerAll()
    const ws = WS_INSTANCES[0]
    act(() => {
      ws.simulateOpen()
      ws.simulateMessage(SNAPSHOT)
    })
    await settle()
    expect(reads).toHaveLength(1)
    act(() => { ws.simulateMessage(openCard(1)) })
    await answerAll()
    expect(tray.titles()).toEqual(['Card 1'])
  })

  it('reads once per socket, not once per frame', async () => {
    mount()
    await settle()
    await answerAll()
    const ws = WS_INSTANCES[0]
    act(() => {
      ws.simulateOpen()
      ws.simulateMessage(SNAPSHOT)
      ws.simulateMessage({ type: 'dashboard', data: {} })
    })
    await settle()
    expect(reads).toHaveLength(1)
  })

  it('a card opened while the socket was down is in the read the new socket\'s first frame starts; the old read is cancelled', async () => {
    const tray = mount()
    await settle()
    await answerAll()
    const first = WS_INSTANCES[0]
    act(() => {
      first.simulateOpen()
      first.simulateMessage(SNAPSHOT)
    })
    await settle()
    const old = reads[0]
    act(() => { first.simulateClose() })
    // The gateway restarts and a Bot opens a card in the new run.
    gateway.epoch = 2
    gateway.seq = 1
    gateway.cards = []
    openCard(2)
    act(() => { vi.runOnlyPendingTimers() })
    const second = WS_INSTANCES[1]
    act(() => { second.simulateOpen() })
    await settle()
    expect(old.signal?.aborted).toBe(true)
    act(() => { second.simulateMessage(SNAPSHOT) })
    await settle()
    await answerAll()
    expect(tray.titles()).toEqual(['Card 2'])
  })

  it('a gateway whose first frame is not the slots snapshot still starts the read on it', async () => {
    const tray = mount()
    await settle()
    await answerAll()
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    openCard(1)
    act(() => { ws.simulateMessage({ type: 'dashboard', data: {} }) })
    await settle()
    await answerAll()
    expect(tray.titles()).toEqual(['Card 1'])
  })

  it('reads nothing while the preview is off', async () => {
    preview.on = false
    mount()
    await settle()
    const ws = WS_INSTANCES[0]
    act(() => {
      ws.simulateOpen()
      ws.simulateMessage(SNAPSHOT)
    })
    await settle()
    expect(reads).toHaveLength(0)
  })
})
