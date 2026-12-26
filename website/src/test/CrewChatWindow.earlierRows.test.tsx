/**
 * A peer session longer than the crew window's first page. The window reads
 * the peer's newest page; while the peer reports older rows it shows "Load
 * earlier messages", and each press reads the next older page at the peer's
 * own cursor (`before=<next_before>`), back to the session's first row.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import { i18nT } from '../i18n/t'

const mocks = vi.hoisted(() => ({
  crewPeerGet: vi.fn(), crewPeerPost: vi.fn(), listInstances: vi.fn(), instancesCapabilities: vi.fn(), instancesApprovalState: vi.fn(),
}))
// Every other client call (the shared composer's own reads) answers empty.
vi.mock('../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../api/client')>('../api/client')).ApiError,
  api: new Proxy(mocks as Record<string | symbol, unknown>, {
    get: (t, prop) => {
      if (!(prop in t)) t[prop] = vi.fn().mockResolvedValue(prop === 'slashCommands' ? [] : {})
      return t[prop]
    },
  }),
  SEARCH_MIN_CHARS: 2,
}))

import CrewChatWindow from '../pages/chat/crew-window/CrewChatWindow'
import { openCrewWindow, closeCrewWindow, useCrewWindow, writeCrewDraft } from '../pages/chat/crew-window/crewWindowStore'

class FakeEventSource {
  static all: FakeEventSource[] = []
  static CLOSED = 2
  readyState = 0
  listeners: Record<string, ((e: MessageEvent) => void)[]> = {}
  close = vi.fn()
  constructor(public url: string) { FakeEventSource.all.push(this) }
  addEventListener(type: string, fn: (e: MessageEvent) => void) { (this.listeners[type] ||= []).push(fn) }
  emit(type: string, data: unknown) {
    for (const fn of this.listeners[type] || []) fn({ data: JSON.stringify(data) } as MessageEvent)
  }
}

function Host() {
  const target = useCrewWindow()
  return target ? <CrewChatWindow target={target} /> : null
}

function renderWindow() {
  const store = createTestStore({
    instances: { warm: { 'cd-1': { local_port: 1, token: 't' } } } as unknown as RootState['instances'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}><Provider store={store}><MemoryRouter><Host /></MemoryRouter></Provider></QueryClientProvider>,
  )
}

/** How many rows the peer holds: `row 0`..`row <peerRows - 1>`. */
let peerRows: number
/** Rows per answer. Every read asks for 200; a heavy session's newest 200
 *  rows are over the peer's page byte budget, so it sends fewer. */
const PAGE_ROWS = 20
const row = (i: number) => ({ role: i % 2 ? 'assistant' : 'user', content: `row ${i}`, ts: `t${String(i).padStart(4, '0')}`, meta: { mid: `m${i}` } })
/** The peer's answer to a slot-detail read: the byte-cut page that ends at
 *  `before` (the newest rows without one), with the peer's own cursor. */
function peerPage(path: string) {
  const before = new URLSearchParams(path.split('?')[1]).get('before')
  const end = before === null ? peerRows : Number(before)
  const from = Math.max(0, end - PAGE_ROWS)
  return { running: false, messages: Array.from({ length: end - from }, (_, i) => row(from + i)), next_before: from, has_more: from > 0 }
}
const peerAnswer = (_id: string, path: string) => path === 'api/chat/slots?crew=all'
  ? Promise.resolve([{ key: 'k1', title: 'Long peer chat', running: false, interrupted: false }])
  : Promise.resolve(peerPage(path))

/** A peer row lands only after two chained queries (capabilities, then the slot detail). */
const PEER_ROW_WAIT = { timeout: 5000 }
const NEWEST = 'api/chat/slots/k1?limit=200'
const older = (before: number) => `${NEWEST}&before=${before}`
const detailReads = () => mocks.crewPeerGet.mock.calls.map(c => c[1] as string).filter(p => p.startsWith('api/chat/slots/k1?'))
const feed = () => FakeEventSource.all[FakeEventSource.all.length - 1]
const transcript = () => screen.getByTestId('crew-window-dock').previousElementSibling as HTMLElement
/** Every `row N` the transcript draws, in screen order. */
const drawnRows = () => within(transcript()).getAllByText(/^row \d+$/).map(el => el.textContent)
const rowsFrom = (from: number, to: number) => Array.from({ length: to - from }, (_, i) => `row ${from + i}`)
/** The bar once it takes a press: shown, and not busy with the last one. */
async function pressableBar(): Promise<HTMLElement> {
  await waitFor(() => expect(screen.getByTestId('load-earlier-messages')).toHaveAttribute('aria-busy', 'false'), PEER_ROW_WAIT)
  return screen.getByTestId('load-earlier-messages')
}

beforeEach(() => {
  FakeEventSource.all = []
  vi.stubGlobal('EventSource', FakeEventSource)
  sessionStorage.clear()
  writeCrewDraft({ instanceId: 'cd-1', key: 'k1' }, '')
  peerRows = 60
  // The owned mocks only: the client Proxy keeps its empty defaults on `mocks` too.
  for (const m of [mocks.crewPeerGet, mocks.crewPeerPost, mocks.listInstances, mocks.instancesCapabilities, mocks.instancesApprovalState]) m.mockReset()
  mocks.listInstances.mockResolvedValue({ instances: [{ id: 'cd-1', name: 'devbox' }] })
  mocks.crewPeerGet.mockImplementation(peerAnswer)
  mocks.crewPeerPost.mockResolvedValue({ ok: true })
  mocks.instancesCapabilities.mockResolvedValue({ version_match: true, version: '0.9.0', local_version: '0.9.0' })
  mocks.instancesApprovalState.mockResolvedValue({ yolo: false })
  openCrewWindow({ instanceId: 'cd-1', key: 'k1' })
})

afterEach(() => {
  act(() => { closeCrewWindow() })
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('CrewChatWindow loads earlier messages of a long peer session', () => {
  it('offers "Load earlier messages" over the newest page, and a press draws the next older page', async () => {
    renderWindow()
    const bar = await pressableBar()
    expect(drawnRows()).toEqual(rowsFrom(40, 60))
    expect(detailReads()).toEqual([NEWEST])
    fireEvent.click(bar)
    expect(await screen.findByText('row 20', undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    expect(detailReads()).toEqual([NEWEST, older(40)])
    expect(drawnRows()).toEqual(rowsFrom(20, 60))
  })

  it('walks back to the first message one page per press, then the bar goes', async () => {
    // Four presses: past the two a 500-row ceiling would allow from 200.
    peerRows = 100
    renderWindow()
    for (const before of [80, 60, 40, 20]) {
      fireEvent.click(await pressableBar())
      await screen.findByText(`row ${before - PAGE_ROWS}`, undefined, PEER_ROW_WAIT)
    }
    expect(detailReads()).toEqual([NEWEST, older(80), older(60), older(40), older(20)])
    expect(drawnRows()).toEqual(rowsFrom(0, 100))
    expect(screen.queryByTestId('load-earlier-messages')).toBeNull()
  })

  it('turns a failed older read into Retry, keeps the rows on screen, and Retry reads the same page', async () => {
    let failures = 1
    mocks.crewPeerGet.mockImplementation((id: string, path: string) =>
      path === older(40) && failures-- > 0 ? Promise.reject(new Error('tunnel dropped')) : peerAnswer(id, path))
    renderWindow()
    fireEvent.click(await pressableBar())
    await waitFor(() => expect(screen.getByTestId('load-earlier-messages')).toHaveTextContent(i18nT('pages.chat.earlierMessagesBar.retry')), PEER_ROW_WAIT)
    // The rows on screen are still loaded: the failure is the bar's alone.
    expect(screen.queryByText(i18nT('pages.chat.crewWindow.load_failed', { name: 'devbox' }))).toBeNull()
    expect(drawnRows()).toEqual(rowsFrom(40, 60))
    fireEvent.click(await pressableBar())
    expect(await screen.findByText('row 20', undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    expect(detailReads()).toEqual([NEWEST, older(40), older(40)])
  })

  it('keeps the loaded older rows across a close and reopen, and the next press reads on from them', async () => {
    renderWindow()
    fireEvent.click(await pressableBar())
    await screen.findByText('row 20', undefined, PEER_ROW_WAIT)
    act(() => { closeCrewWindow() })
    mocks.crewPeerGet.mockClear()
    // A row the reopen's re-read brings, so the test sees that read land.
    peerRows = 61
    act(() => { openCrewWindow({ instanceId: 'cd-1', key: 'k1' }) })
    await screen.findByText('row 60', undefined, PEER_ROW_WAIT)
    expect(drawnRows()).toEqual(rowsFrom(20, 61))
    expect(detailReads()).toEqual([NEWEST])
    fireEvent.click(await pressableBar())
    expect(await screen.findByText('row 0', undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    expect(detailReads()).toEqual([NEWEST, older(20)])
  })

  it('offers no bar when the peer holds nothing older', async () => {
    peerRows = 12
    renderWindow()
    expect(await screen.findByText('row 0', undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    expect(screen.queryByTestId('load-earlier-messages')).toBeNull()
  })

  it('keeps an open Edit & Resend draft when earlier rows land above it', async () => {
    renderWindow()
    const bar = await pressableBar()
    const bubble = screen.getByText('row 56').closest('[data-chat-scope]') as HTMLElement
    fireEvent.click(within(bubble).getByRole('button', { name: i18nT('pages.chat.userMessage.edit_resend') }))
    const editor = within(bubble).getByRole('textbox', { name: i18nT('pages.chat.userMessage.edit_message') })
    fireEvent.change(editor, { target: { value: 'my unsent rewrite' } })
    fireEvent.click(bar)
    await screen.findByText('row 20', undefined, PEER_ROW_WAIT)
    expect(screen.getByDisplayValue('my unsent rewrite')).toBe(editor)
  })

  /** The window over a laid-out scroller, opened on the newest page that a
   *  press extends back to `row 20`. happy-dom lays nothing out: every
   *  transcript row is ROW_H tall, stacked under the bar in display order, and
   *  the scroller keeps the scrollTop it is given. The reader starts at the
   *  top, where the bar is. */
  const SCROLL_HEIGHT = 1000
  async function openAtTop() {
    const ROW_H = 100
    const BAR_H = 40
    const view = { top: 0 }
    const rect = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
      const idx = this.getAttribute('data-display-index')
      const y = idx == null ? 0 : BAR_H + Number(idx) * ROW_H - view.top
      return { top: y, bottom: idx == null ? 0 : y + ROW_H, height: idx == null ? 0 : ROW_H, left: 0, right: 0, width: 0, x: 0, y, toJSON: () => ({}) } as DOMRect
    })
    onTestFinished(() => rect.mockRestore())
    renderWindow()
    const bar = await pressableBar()
    const scroller = transcript()
    Object.defineProperty(scroller, 'scrollHeight', { configurable: true, get: () => SCROLL_HEIGHT })
    Object.defineProperty(scroller, 'clientHeight', { configurable: true, get: () => 400 })
    Object.defineProperty(scroller, 'scrollTop', { configurable: true, get: () => view.top, set: (v: number) => { view.top = v } })
    view.top = 0
    fireEvent.scroll(scroller)
    return { bar, scroller, view }
  }

  it('keeps the reader on the row they were reading when earlier rows land above it', async () => {
    const { bar, view } = await openAtTop()
    const reading = (text: string) => screen.getByText(text).closest('[data-display-index]')!.getBoundingClientRect().bottom
    const before = reading('row 40')
    fireEvent.click(bar)
    await screen.findByText('row 20', undefined, PEER_ROW_WAIT)
    expect(view.top).toBeGreaterThan(0)
    expect(reading('row 40')).toBe(before)
  })

  it('keeps following the bottom when the reader went back there before the earlier rows landed', async () => {
    const { bar, scroller, view } = await openAtTop()
    fireEvent.click(bar)
    view.top = SCROLL_HEIGHT - 400
    fireEvent.scroll(scroller)
    await screen.findByText('row 20', undefined, PEER_ROW_WAIT)
    expect(view.top).toBe(SCROLL_HEIGHT)
  })

  it('keeps the older rows, and the row between the pages, when the peer pushes a new row', async () => {
    renderWindow()
    fireEvent.click(await pressableBar())
    await screen.findByText('row 20', undefined, PEER_ROW_WAIT)
    // The newest page becomes rows 41..60, so row 40 is in neither page.
    peerRows = 61
    await act(async () => { feed().emit('chat_message', { slot: 'k1' }) })
    await screen.findByText('row 60', undefined, PEER_ROW_WAIT)
    expect(drawnRows()).toEqual(rowsFrom(20, 61))
  })

  it('drops the held older rows when the newest page starts at a display floor', async () => {
    renderWindow()
    fireEvent.click(await pressableBar())
    await screen.findByText('row 20', undefined, PEER_ROW_WAIT)
    // A fresh tab on the peer: its next run's page starts at the floor, where the
    // held rows end, and the peer serves nothing older.
    mocks.crewPeerGet.mockImplementation((id: string, path: string) => path === NEWEST
      ? Promise.resolve({ running: false, messages: [row(60), row(61)], next_before: 60, has_more: false })
      : peerAnswer(id, path))
    await act(async () => { feed().emit('chat_message', { slot: 'k1' }) })
    await screen.findByText('row 61', undefined, PEER_ROW_WAIT)
    expect(drawnRows()).toEqual(rowsFrom(60, 62))
    expect(screen.queryByTestId('load-earlier-messages')).toBeNull()
  })

  it('drops the held older rows when the peer rewound inside them and more than a page of new rows followed', async () => {
    renderWindow()
    fireEvent.click(await pressableBar())
    await screen.findByText('row 20', undefined, PEER_ROW_WAIT)
    // Rewound at row 44 on the peer's own dashboard, then 25 new rows (44..68): the
    // newest page starts at 49, inside the held rows, on a row the window never held.
    const fresh = (i: number) => ({ role: i % 2 ? 'assistant' : 'user', content: `new ${i}`, ts: `u${String(i).padStart(4, '0')}`, meta: { mid: `n${i}` } })
    mocks.crewPeerGet.mockImplementation((id: string, path: string) => path === NEWEST
      ? Promise.resolve({ running: false, messages: Array.from({ length: PAGE_ROWS }, (_, i) => fresh(49 + i)), next_before: 49, has_more: true })
      : peerAnswer(id, path))
    await act(async () => { feed().emit('chat_message', { slot: 'k1' }) })
    await screen.findByText('new 68', undefined, PEER_ROW_WAIT)
    expect(within(transcript()).queryAllByText(/^row \d+$/)).toEqual([])
    expect(within(transcript()).getAllByText(/^new \d+$/).map(el => el.textContent)).toEqual(Array.from({ length: PAGE_ROWS }, (_, i) => `new ${49 + i}`))
    expect(await pressableBar()).toBeInTheDocument()
  })

  it('keeps an older page whose press was in flight when a refresh landed', async () => {
    let answerPress: () => void = () => {}
    mocks.crewPeerGet.mockImplementation((id: string, path: string) => path === older(40)
      ? new Promise(resolve => { answerPress = () => resolve(peerAnswer(id, path)) })
      : peerAnswer(id, path))
    renderWindow()
    fireEvent.click(await pressableBar())
    await waitFor(() => expect(detailReads()).toEqual([NEWEST, older(40)]), PEER_ROW_WAIT)
    peerRows = 61
    await act(async () => { feed().emit('chat_message', { slot: 'k1' }) })
    await screen.findByText('row 60', undefined, PEER_ROW_WAIT)
    expect(drawnRows()).toEqual(rowsFrom(40, 61))
    await act(async () => { answerPress() })
    expect(await screen.findByText('row 20', undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    expect(drawnRows()).toEqual(rowsFrom(20, 61))
  })

  it('keeps a distinct older row that shares a mid with a held row', async () => {
    // The peer's row 30 carries row 50's mid at its own time.
    mocks.crewPeerGet.mockImplementation((id: string, path: string) => {
      if (path !== older(40)) return peerAnswer(id, path)
      const page = peerPage(path)
      return Promise.resolve({ ...page, messages: page.messages.map(m => (m.content === 'row 30' ? { ...m, meta: { mid: 'm50' } } : m)) })
    })
    renderWindow()
    fireEvent.click(await pressableBar())
    await screen.findByText('row 20', undefined, PEER_ROW_WAIT)
    expect(drawnRows()).toEqual(rowsFrom(20, 60))
  })

  it('drops an older page that was in flight when a refresh replaced the held rows', async () => {
    // Built before the rewind: the peer's rows 20..39 as they were.
    const stale = peerPage(older(40))
    let answerPress: () => void = () => {}
    mocks.crewPeerGet.mockImplementation((id: string, path: string) => path === older(40)
      ? new Promise(resolve => { answerPress = () => resolve(stale) })
      : peerAnswer(id, path))
    renderWindow()
    fireEvent.click(await pressableBar())
    await waitFor(() => expect(detailReads()).toEqual([NEWEST, older(40)]), PEER_ROW_WAIT)
    // Rewound at row 30 on the peer's own dashboard, then 30 new rows (30..59):
    // the newest page starts at 40 again, on a row the window never held.
    const fresh = (i: number) => ({ role: i % 2 ? 'assistant' : 'user', content: `new ${i}`, ts: `u${String(i).padStart(4, '0')}`, meta: { mid: `n${i}` } })
    const rewound = (from: number, to: number) => Array.from({ length: to - from }, (_, i) => (from + i < 30 ? row(from + i) : fresh(from + i)))
    mocks.crewPeerGet.mockImplementation((id: string, path: string) => path === NEWEST
      ? Promise.resolve({ running: false, messages: rewound(40, 60), next_before: 40, has_more: true })
      : path === older(40)
        ? Promise.resolve({ running: false, messages: rewound(20, 40), next_before: 20, has_more: true })
        : peerAnswer(id, path))
    await act(async () => { feed().emit('chat_message', { slot: 'k1' }) })
    await screen.findByText('new 59', undefined, PEER_ROW_WAIT)
    await act(async () => { answerPress() })
    const bar = await pressableBar()
    expect(within(transcript()).queryAllByText(/^row \d+$/)).toEqual([])
    expect(within(transcript()).getAllByText(/^new \d+$/).map(el => el.textContent)).toEqual(Array.from({ length: PAGE_ROWS }, (_, i) => `new ${40 + i}`))
    fireEvent.click(bar)
    await screen.findByText('row 20', undefined, PEER_ROW_WAIT)
    expect(detailReads()).toEqual([NEWEST, older(40), NEWEST, older(40)])
    expect(within(transcript()).getAllByText(/^(row|new) \d+$/).map(el => el.textContent)).toEqual([...rowsFrom(20, 30), ...Array.from({ length: 30 }, (_, i) => `new ${30 + i}`)])
  })

  it('keeps the bar busy across a close and reopen while an older read is in flight, and drops its page when the reopen replaced the rows', async () => {
    // Built before the rewind: the peer's rows 20..39 as they were.
    const stale = peerPage(older(40))
    let answerPress: () => void = () => {}
    mocks.crewPeerGet.mockImplementation((id: string, path: string) => path === older(40)
      ? new Promise(resolve => { answerPress = () => resolve(stale) })
      : peerAnswer(id, path))
    renderWindow()
    fireEvent.click(await pressableBar())
    await waitFor(() => expect(detailReads()).toEqual([NEWEST, older(40)]), PEER_ROW_WAIT)
    act(() => { closeCrewWindow() })
    // Rewound at row 30 while the window was closed, then 30 new rows (30..59):
    // the newest page starts at 40 again, on a row the window never held.
    const fresh = (i: number) => ({ role: i % 2 ? 'assistant' : 'user', content: `new ${i}`, ts: `u${String(i).padStart(4, '0')}`, meta: { mid: `n${i}` } })
    const rewound = (from: number, to: number) => Array.from({ length: to - from }, (_, i) => (from + i < 30 ? row(from + i) : fresh(from + i)))
    mocks.crewPeerGet.mockImplementation((id: string, path: string) => path === NEWEST
      ? Promise.resolve({ running: false, messages: rewound(40, 60), next_before: 40, has_more: true })
      : peerAnswer(id, path))
    act(() => { openCrewWindow({ instanceId: 'cd-1', key: 'k1' }) })
    await screen.findByText('new 59', undefined, PEER_ROW_WAIT)
    const busy = screen.getByTestId('load-earlier-messages')
    expect(busy).toHaveAttribute('aria-busy', 'true')
    fireEvent.click(busy)
    await act(async () => { answerPress() })
    await pressableBar()
    expect(detailReads()).toEqual([NEWEST, older(40), NEWEST])
    expect(within(transcript()).queryAllByText(/^row \d+$/)).toEqual([])
    expect(within(transcript()).getAllByText(/^new \d+$/).map(el => el.textContent)).toEqual(Array.from({ length: PAGE_ROWS }, (_, i) => `new ${40 + i}`))
  })
})
