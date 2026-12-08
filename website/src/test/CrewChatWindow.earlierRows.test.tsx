/**
 * A peer session longer than the crew window's first read (#48528). The window
 * asks the peer for its newest 200 rows; while the peer reports older ones it
 * shows "Load earlier messages", as the app chat embed does, and each press
 * reads a page more, up to the slot-detail handler's ceiling.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import { EMBED_PAGE_LIMIT, EMBED_PAGE_LIMIT_MAX } from '../app-sdk/ChatEmbed'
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

const TOTAL = 600
const row = (i: number) => ({ role: i % 2 ? 'assistant' : 'user', content: `row ${i}`, ts: `t${String(i).padStart(4, '0')}` })
/** The peer's answer to `?limit=<n>`: its newest `n` rows (few are rendered
 *  per answer to keep the test fast, the request and `has_more` are what count). */
let olderRows: boolean
const peerDetail = (limit: number) => {
  const from = Math.max(0, TOTAL - limit)
  return { running: false, messages: Array.from({ length: 20 }, (_, i) => row(from + i)), has_more: olderRows && from > 0 }
}

/** A peer row lands only after two chained queries (capabilities, then the slot detail). */
const PEER_ROW_WAIT = { timeout: 5000 }
const detailReads = () => mocks.crewPeerGet.mock.calls.map(c => c[1] as string).filter(p => p.startsWith('api/chat/slots/k1?'))

beforeEach(() => {
  FakeEventSource.all = []
  vi.stubGlobal('EventSource', FakeEventSource)
  sessionStorage.clear()
  writeCrewDraft({ instanceId: 'cd-1', key: 'k1' }, '')
  olderRows = true
  mocks.listInstances.mockResolvedValue({ instances: [{ id: 'cd-1', name: 'devbox' }] })
  mocks.crewPeerGet.mockImplementation((_id: string, path: string) => {
    if (path === 'api/chat/slots?crew=all') return Promise.resolve([{ key: 'k1', title: 'Long peer chat', running: false, interrupted: false }])
    return Promise.resolve(peerDetail(Number(new URLSearchParams(path.split('?')[1]).get('limit'))))
  })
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

const firstRowOfWindow = (limit: number) => `row ${TOTAL - limit}`
const wider = EMBED_PAGE_LIMIT * 2

describe('CrewChatWindow loads earlier messages of a long peer session', () => {
  it('offers "Load earlier messages" while the peer reports older rows, and a press reads a wider window', async () => {
    renderWindow()
    const bar = await screen.findByTestId('load-earlier-messages', undefined, PEER_ROW_WAIT)
    expect(screen.getByText(firstRowOfWindow(EMBED_PAGE_LIMIT))).toBeInTheDocument()
    expect(detailReads()).toEqual([`api/chat/slots/k1?limit=${EMBED_PAGE_LIMIT}`])
    fireEvent.click(bar)
    expect(await screen.findByText(firstRowOfWindow(wider), undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    expect(detailReads()).toContain(`api/chat/slots/k1?limit=${wider}`)
  })

  it('stops offering the bar at the handler ceiling', async () => {
    renderWindow()
    fireEvent.click(await screen.findByTestId('load-earlier-messages', undefined, PEER_ROW_WAIT))
    await screen.findByText(firstRowOfWindow(wider), undefined, PEER_ROW_WAIT)
    fireEvent.click(screen.getByTestId('load-earlier-messages'))
    // The peer still holds older rows past the ceiling: the bar goes anyway,
    // since a wider ask would be clamped to the same window.
    expect(await screen.findByText(firstRowOfWindow(EMBED_PAGE_LIMIT_MAX), undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    expect(detailReads()).toContain(`api/chat/slots/k1?limit=${EMBED_PAGE_LIMIT_MAX}`)
    expect(screen.queryByTestId('load-earlier-messages')).toBeNull()
  })

  it('turns a failed wider read into Retry at that same window', async () => {
    const answer = mocks.crewPeerGet.getMockImplementation()!
    let failures = 1
    mocks.crewPeerGet.mockImplementation((id: string, path: string) =>
      path.endsWith(`?limit=${wider}`) && failures-- > 0 ? Promise.reject(new Error('tunnel dropped')) : answer(id, path))
    renderWindow()
    fireEvent.click(await screen.findByTestId('load-earlier-messages', undefined, PEER_ROW_WAIT))
    await waitFor(() => expect(screen.getByTestId('load-earlier-messages')).toHaveTextContent(i18nT('pages.chat.earlierMessagesBar.retry')), PEER_ROW_WAIT)
    fireEvent.click(screen.getByTestId('load-earlier-messages'))
    expect(await screen.findByText(firstRowOfWindow(wider), undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    expect(detailReads().slice(-2)).toEqual([`api/chat/slots/k1?limit=${wider}`, `api/chat/slots/k1?limit=${wider}`])
  })

  it('reports a failed wider read on the bar alone, not as a failed session load', async () => {
    const answer = mocks.crewPeerGet.getMockImplementation()!
    mocks.crewPeerGet.mockImplementation((id: string, path: string) =>
      path.endsWith(`?limit=${wider}`) ? Promise.reject(new Error('tunnel dropped')) : answer(id, path))
    renderWindow()
    fireEvent.click(await screen.findByTestId('load-earlier-messages', undefined, PEER_ROW_WAIT))
    await waitFor(() => expect(screen.getByTestId('load-earlier-messages')).toHaveTextContent(i18nT('pages.chat.earlierMessagesBar.retry')), PEER_ROW_WAIT)
    expect(screen.queryByText(i18nT('pages.chat.crewWindow.load_failed', { name: 'devbox' }))).toBeNull()
    expect(screen.getByText(firstRowOfWindow(EMBED_PAGE_LIMIT))).toBeInTheDocument()
  })

  it('does not turn a failed refresh of a landed wider window into Retry', async () => {
    renderWindow()
    fireEvent.click(await screen.findByTestId('load-earlier-messages', undefined, PEER_ROW_WAIT))
    await screen.findByText(firstRowOfWindow(wider), undefined, PEER_ROW_WAIT)
    mocks.crewPeerGet.mockImplementation(() => Promise.reject(new Error('tunnel dropped')))
    const feed = FakeEventSource.all[FakeEventSource.all.length - 1]
    await act(async () => { feed.emit('chat_message', { slot: 'k1' }) })
    // The refresh's failure shows as the window's own load notice...
    expect(await screen.findByText(i18nT('pages.chat.crewWindow.load_failed', { name: 'devbox' }), undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    // ...and the bar, whose window already landed, still offers the next page.
    expect(screen.getByTestId('load-earlier-messages')).toHaveTextContent(i18nT('pages.chat.earlierMessagesBar.load_earlier_messages'))
  })

  it('reopens a widened session at its cached window, and the next press reads wider still', async () => {
    renderWindow()
    fireEvent.click(await screen.findByTestId('load-earlier-messages', undefined, PEER_ROW_WAIT))
    await screen.findByText(firstRowOfWindow(wider), undefined, PEER_ROW_WAIT)
    act(() => { closeCrewWindow() })
    mocks.crewPeerGet.mockClear()
    act(() => { openCrewWindow({ instanceId: 'cd-1', key: 'k1' }) })
    const bar = await screen.findByTestId('load-earlier-messages', undefined, PEER_ROW_WAIT)
    expect(screen.getByText(firstRowOfWindow(wider))).toBeInTheDocument()
    expect(detailReads()).toEqual(detailReads().map(() => `api/chat/slots/k1?limit=${wider}`))
    fireEvent.click(bar)
    expect(await screen.findByText(firstRowOfWindow(EMBED_PAGE_LIMIT_MAX), undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    expect(detailReads()).toContain(`api/chat/slots/k1?limit=${EMBED_PAGE_LIMIT_MAX}`)
  })

  it('offers no bar when the peer holds nothing older', async () => {
    olderRows = false
    renderWindow()
    expect(await screen.findByText(firstRowOfWindow(EMBED_PAGE_LIMIT), undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    expect(screen.queryByTestId('load-earlier-messages')).toBeNull()
  })

  it('keeps an open Edit & Resend draft when earlier rows land above it', async () => {
    // The wider window holds the first one's rows at its tail, as a real peer
    // answers: every loaded row moves down by the rows that land above it.
    mocks.crewPeerGet.mockImplementation((_id: string, path: string) => {
      if (path === 'api/chat/slots?crew=all') return Promise.resolve([{ key: 'k1', title: 'Long peer chat', running: false, interrupted: false }])
      const shown = Number(new URLSearchParams(path.split('?')[1]).get('limit')) === EMBED_PAGE_LIMIT ? 10 : 20
      return Promise.resolve({ running: false, messages: Array.from({ length: shown }, (_, i) => row(TOTAL - shown + i)), has_more: true })
    })
    renderWindow()
    const bar = await screen.findByTestId('load-earlier-messages', undefined, PEER_ROW_WAIT)
    const bubble = screen.getByText(`row ${TOTAL - 4}`).closest('[data-chat-scope]') as HTMLElement
    fireEvent.click(within(bubble).getByRole('button', { name: i18nT('pages.chat.userMessage.edit_resend') }))
    const editor = within(bubble).getByRole('textbox', { name: i18nT('pages.chat.userMessage.edit_message') })
    fireEvent.change(editor, { target: { value: 'my unsent rewrite' } })
    fireEvent.click(bar)
    await screen.findByText(`row ${TOTAL - 20}`, undefined, PEER_ROW_WAIT)
    expect(screen.getByDisplayValue('my unsent rewrite')).toBe(editor)
  })

  /** The window over a laid-out scroller, opened on 9 rows that the wider
   *  read extends to 20. happy-dom lays nothing out: every transcript row is
   *  ROW_H tall, stacked under the bar in display order, and the scroller
   *  keeps the scrollTop it is given. The reader starts at the top, where the bar is. */
  const SCROLL_HEIGHT = 1000
  async function openAtTop() {
    mocks.crewPeerGet.mockImplementation((_id: string, path: string) => {
      if (path === 'api/chat/slots?crew=all') return Promise.resolve([{ key: 'k1', title: 'Long peer chat', running: false, interrupted: false }])
      const shown = Number(new URLSearchParams(path.split('?')[1]).get('limit')) === EMBED_PAGE_LIMIT ? 9 : 20
      return Promise.resolve({ running: false, messages: Array.from({ length: shown }, (_, i) => row(TOTAL - shown + i)), has_more: true })
    })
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
    const bar = await screen.findByTestId('load-earlier-messages', undefined, PEER_ROW_WAIT)
    const scroller = screen.getByTestId('crew-window-dock').previousElementSibling as HTMLElement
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
    const before = reading(`row ${TOTAL - 9}`)
    fireEvent.click(bar)
    await screen.findByText(`row ${TOTAL - 20}`, undefined, PEER_ROW_WAIT)
    expect(view.top).toBeGreaterThan(0)
    expect(reading(`row ${TOTAL - 9}`)).toBe(before)
  })

  it('keeps following the bottom when the reader went back there before the earlier rows landed', async () => {
    const { bar, scroller, view } = await openAtTop()
    fireEvent.click(bar)
    view.top = SCROLL_HEIGHT - 400
    fireEvent.scroll(scroller)
    await screen.findByText(`row ${TOTAL - 20}`, undefined, PEER_ROW_WAIT)
    expect(view.top).toBe(SCROLL_HEIGHT)
  })

  it('keeps the wider window when the peer pushes a new row', async () => {
    renderWindow()
    fireEvent.click(await screen.findByTestId('load-earlier-messages', undefined, PEER_ROW_WAIT))
    await screen.findByText(firstRowOfWindow(wider), undefined, PEER_ROW_WAIT)
    mocks.crewPeerGet.mockClear()
    const feed = FakeEventSource.all[FakeEventSource.all.length - 1]
    await act(async () => { feed.emit('chat_message', { slot: 'k1' }) })
    await waitFor(() => expect(detailReads().length).toBeGreaterThan(0), PEER_ROW_WAIT)
    expect(detailReads()).toEqual(detailReads().map(() => `api/chat/slots/k1?limit=${wider}`))
  })
})
