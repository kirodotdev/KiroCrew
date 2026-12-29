/**
 * The chat page with the `crew_api_data` preview on: the chat switch and the slot
 * refresh draw finished assistant replies and tool calls from the chat's Crew API
 * items, including on the first visit. User rows, the running turn and every row
 * without one match keep `/api`; no row is added, removed or moved. A teammate, an
 * incognito chat, a look-preview frame, a refused or late items read, every other
 * caller and App Kit's `ChatEmbed` draw the `/api` page.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import React from 'react'
import { act, render, screen, waitFor } from '@testing-library/react'
import { Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import { __resetAuthRecoveryStateForTests, api } from '../api/client'
import type { ChatMessage } from '../types'
import { PREVIEW_CREW_API_DATA, setPreviewFlag } from '../utils/previewFlags'
import { CREW_CHAT_ID_PROBE_TIMEOUT_MS, probeCrewChatId, resetCrewChatIdCache } from '../api/chatCrewApi'
import {
  CREW_ITEMS_GRACE_MS,
  crewItemsRows,
  drawFromItems,
  fetchSlotDetail,
  normalizeSlotDetail,
  refreshSlot,
  switchSlot,
  warmSlotCache,
} from '../store/chatSlice'
import { store as dashboardStore } from '../store'
import ChatPage from '../pages/ChatPage'
import ChatMessageList from '../app-sdk/ChatMessageList'
import ToolCallLine from '../pages/chat/ToolCallLine'
import { createTestStore, renderWithProviders } from './helpers'
import type { RootState } from '../store'

const mockAppGet = vi.fn()
vi.mock('../app-sdk/index', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../app-sdk/index')>()),
  useAppApi: () => ({ get: mockAppGet, post: vi.fn() }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'

const SLOT = 'slot-1'
const CHAT = 'chat_abc'
const T = (s: number) => `2026-12-17T00:00:${String(s).padStart(2, '0')}Z`

const ROWS: ChatMessage[] = [
  { role: 'user', content: 'list files', cls: '', ts: T(0), meta: { mid: 'u1' } },
  { role: 'tool', content: 'Tool: shell', cls: '', ts: T(1), meta: { mid: 't1', tool_call_id: 'c1', tool_name: 'shell', input: 'ls', output: 'a.txt', done: true } },
  { role: 'tool', content: 'Tool: shell', cls: '', ts: T(2), meta: { mid: 't2', tool_call_id: 'c2', tool_name: 'shell', input: 'rm a.txt', done: true } },
  { role: 'tool', content: 'Refused: shell — not allowed', cls: '', ts: T(2), meta: { mid: 't3', tool_call_id: 'c2' } },
  { role: 'assistant', content: 'one file', cls: '', ts: T(3), meta: { mid: 'a1' } },
]
const detail = (messages: ChatMessage[] = ROWS, running = false) =>
  ({ messages, running, has_more: false, total: messages.length, queue: [] })

const message = (role: string, text: string, ts: string | null) =>
  ({ type: 'message', role, status: 'completed', content: [{ type: 'output_text', text }], crew: { ts } })
const call = (id: string, ts: string, over: Record<string, unknown>) =>
  ({ type: 'mcp_call', server_label: 'builtin', name: 'shell', output: null, error: null, crew: { ts, tool_call_id: id }, ...over })

/** What the server writes for {@link ROWS}, newest first, as the route sends it. */
const ITEMS = [
  message('assistant', 'one file', T(3)),
  call('c2', T(2), { arguments: 'rm a.txt', error: 'shell — not allowed' }),
  call('c1', T(1), { arguments: 'ls', output: 'a.txt' }),
  message('user', 'list files', T(0)),
]
/** The same items where every text differs from `/api`. */
const CHANGED = [
  message('assistant', 'one file [REDACTED]', T(3)),
  call('c2', T(2), { arguments: 'rm [REDACTED]', error: 'shell — [REDACTED]' }),
  call('c1', T(1), { arguments: 'ls [REDACTED]', output: '[REDACTED].txt' }),
  message('user', 'list [REDACTED]', T(0)),
]

let log: string[] = []
const crewRequests = () => log.filter(u => u.startsWith('/v1/'))
let probeBody: () => Response | Promise<Response>
let itemsAnswer: (request: Request) => Response | Promise<Response>

const mids = (rows: readonly ChatMessage[]) => rows.map(r => r.meta?.mid)
const fetchDrawnPage = async () => {
  const page = await fetchSlotDetail(SLOT, 100, { crewApi: true })
  return { ...page, messages: drawFromItems(page.messages, page.crewItems?.items ?? [], page.running) }
}
const reply = (rows: ChatMessage[]) => rows.find(m => m.meta?.mid === 'a1')?.content
const publishedReply = ({ messages, crewItemsOverlay }: ReturnType<ReturnType<typeof createTestStore>['getState']>['chat']) =>
  reply(crewItemsRows(messages, crewItemsOverlay))
const draw = (messages: ChatMessage[]) => {
  const { container, unmount } = render(
    <ChatMessageList messages={messages} running={false} transcript={{ sessionId: 'test:crew-api-on' }} />,
  )
  const html = container.innerHTML
  unmount()
  return html
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.setSystemTime(new Date('2026-12-17T12:00:00Z'))
  localStorage.clear()
  resetCrewChatIdCache()
  setPreviewFlag(PREVIEW_CREW_API_DATA, true)
  vi.spyOn(api, 'chatSlotDetail').mockImplementation(async () => detail() as never)
  log = []
  probeBody = () => HttpResponse.json({ ...detail(), crew_chat_id: CHAT })
  itemsAnswer = () => HttpResponse.json({ object: 'list', data: CHANGED, has_more: false })
  server.events.on('request:start', ({ request }) => {
    const url = new URL(request.url)
    log.push(url.pathname + url.search)
  })
  server.use(
    http.get('/api/chat/slots/:slot', () => probeBody()),
    http.get('/v1/crew/chats/:id/items', ({ request }) => itemsAnswer(request)),
  )
})

afterEach(() => {
  server.events.removeAllListeners()
  vi.useRealTimers()
  vi.restoreAllMocks()
  localStorage.clear()
})

describe('crew_api_data on: drawn from items', () => {
  beforeEach(() => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] }))

  it('a first visit draws from items when the probe and read finish within the grace period', async () => {
    const page = await fetchDrawnPage()
    expect(page.messages[4].content).toBe('one file [REDACTED]')
    expect(log).toEqual([
      `/api/chat/slots/${SLOT}?limit=1&crew_chat_id=1`,
      `/v1/crew/chats/${CHAT}/items?order=desc&limit=100`,
    ])
  })

  it('items equal to the rows: the same rows and the same DOM as the /api page', async () => {
    itemsAnswer = () => HttpResponse.json({ object: 'list', data: ITEMS, has_more: false })
    await probeCrewChatId(SLOT)
    const page = await fetchDrawnPage()
    expect(crewRequests()).toEqual([`/v1/crew/chats/${CHAT}/items?order=desc&limit=100`])
    page.messages.forEach((r, i) => expect(r).toBe(ROWS[i]))
    expect(draw(page.messages)).toBe(draw(normalizeSlotDetail(SLOT, detail(), true).messages))
  })

  it('a reply and a tool call draw the item text; the user row keeps /api', async () => {
    await probeCrewChatId(SLOT)
    const page = await fetchDrawnPage()
    expect(mids(page.messages)).toEqual(mids(ROWS))
    expect(page.messages[0]).toBe(ROWS[0])
    expect(page.messages[1].meta).toMatchObject({ input: 'ls [REDACTED]', output: '[REDACTED].txt', mid: 't1' })
    expect(page.messages[2].meta).toMatchObject({ input: 'rm [REDACTED]', mid: 't2' })
    expect(page.messages[3].content).toBe('Refused: shell — [REDACTED]')
    expect(page.messages[4].content).toBe('one file [REDACTED]')
    const html = draw(page.messages)
    expect(html).toContain('one file [REDACTED]')
    expect(html).not.toContain('one file<')
    expect(html).toContain('list files')
    // The tool pill, drawn open, shows the item's output (its Output tab is the one open).
    localStorage.setItem('mc-chat-config', JSON.stringify({ toolCallsStartExpanded: true }))
    const { container, unmount } = renderWithProviders(<ToolCallLine message={page.messages[1]} />, { store: createTestStore() })
    expect(container.textContent).toContain('[REDACTED].txt')
    expect(container.textContent).not.toContain('a.txt')
    unmount()
  })

  it('rows with the same ts, a row with no ts and a refused row with no id keep /api', async () => {
    const rows: ChatMessage[] = [
      ROWS[0],
      { role: 'tool', content: 'Refused: shell — no', cls: '', ts: T(1), meta: { mid: 'r1' } },
      { role: 'assistant', content: 'first', cls: '', ts: T(3), meta: { mid: 'a1' } },
      { role: 'assistant', content: 'second', cls: '', ts: T(3), meta: { mid: 'a2' } },
      { role: 'assistant', content: 'no time', cls: '', meta: { mid: 'a3' } },
    ]
    vi.mocked(api.chatSlotDetail).mockImplementation(async () => detail(rows) as never)
    itemsAnswer = () => HttpResponse.json({
      object: 'list', has_more: false,
      data: [message('assistant', 'X', null), message('assistant', 'Y', T(3)), { ...call('', T(1), { error: 'shell — X' }), crew: { ts: T(1), tool_call_id: null } }],
    })
    await probeCrewChatId(SLOT)
    const page = await fetchDrawnPage()
    page.messages.forEach((r, i) => expect(r).toBe(rows[i]))
  })

  it('a running turn keeps its rows on /api', async () => {
    const rows: ChatMessage[] = [
      ...ROWS,
      { role: 'user', content: 'and dirs?', cls: '', ts: T(10), meta: { mid: 'u2' } },
      { role: 'assistant', content: 'look', cls: '', ts: T(11), meta: { mid: 'a2' } },
    ]
    vi.mocked(api.chatSlotDetail).mockImplementation(async () => detail(rows, true) as never)
    itemsAnswer = () => HttpResponse.json({ object: 'list', has_more: false, data: [message('assistant', 'looked', T(11)), ...CHANGED] })
    await probeCrewChatId(SLOT)
    const page = await fetchDrawnPage()
    expect(mids(page.messages)).toEqual(mids(rows))
    expect(page.messages[4].content).toBe('one file [REDACTED]')
    expect(page.messages[5]).toBe(rows[5])
    expect(page.messages[6]).toBe(rows[6])
  })

  it('switchSlot and refreshSlot draw from items; warmSlotCache reads /api only', async () => {
    await probeCrewChatId(SLOT)
    const store = createTestStore()
    await store.dispatch(switchSlot(SLOT))
    expect(crewRequests()).toHaveLength(1)
    expect(publishedReply(store.getState().chat)).toBe('one file [REDACTED]')
    expect(reply(store.getState().chat.slotMessages[SLOT])).toBe('one file')
    await store.dispatch(refreshSlot(SLOT))
    expect(crewRequests()).toHaveLength(2)
    expect(publishedReply(store.getState().chat)).toBe('one file [REDACTED]')
    await store.dispatch(warmSlotCache('slot-2') as never)
    expect(crewRequests()).toHaveLength(2)
  })

  it.each([['switch', switchSlot], ['refresh', refreshSlot]] as const)('%s draws items after a walk replaces the newest edge', async (_name, load) => {
    const store = createTestStore()
    const older = { ...ROWS[0], ts: '2026-12-16T23:59:59Z', meta: { mid: 'older' } }
    const read = vi.mocked(api.chatSlotDetail)
    setPreviewFlag(PREVIEW_CREW_API_DATA, false)
    read.mockResolvedValueOnce(detail([older]) as never)
    await store.dispatch(switchSlot(SLOT))

    setPreviewFlag(PREVIEW_CREW_API_DATA, true)
    read.mockClear()
    const newest = { ...detail(), total: ROWS.length + 1, has_more: true, next_before: 1 }
    read.mockImplementation(async (_slot, _limit, before) => (before === 1
      ? detail([older])
      : { ...newest, messages: ROWS.map(row => ({ ...row })) }) as never)
    await store.dispatch(load(SLOT))

    expect(read.mock.calls.map(([, , before]) => before)).toEqual([undefined, 1, undefined])
    expect(mids(store.getState().chat.messages)).toEqual(['older', ...mids(ROWS)])
    expect(reply(store.getState().chat.messages)).toBe('one file')
    expect(publishedReply(store.getState().chat)).toBe('one file [REDACTED]')
  })

  it('turning preview off while items wait does not publish them or restore them from cache', async () => {
    const store = createTestStore()
    await store.dispatch(switchSlot(SLOT))
    expect(publishedReply(store.getState().chat)).toBe('one file [REDACTED]')
    let started!: () => void
    let finish!: (response: Response) => void
    const requested = new Promise<void>(resolve => { started = resolve })
    const response = new Promise<Response>(resolve => { finish = resolve })
    itemsAnswer = () => { started(); return response }
    const refreshing = store.dispatch(refreshSlot(SLOT))
    await requested
    setPreviewFlag(PREVIEW_CREW_API_DATA, false)
    finish(HttpResponse.json({ data: CHANGED }))
    await refreshing
    expect(publishedReply(store.getState().chat)).toBe('one file')
    expect(store.getState().chat.crewItemsOverlay).toBeUndefined()

    await store.dispatch(switchSlot('slot-2'))
    const reopen = store.dispatch(switchSlot(SLOT))
    expect(store.getState().chat.activeSlot).toBe(SLOT)
    expect(reply(store.getState().chat.messages)).toBe('one file')
    await reopen
    expect(publishedReply(store.getState().chat)).toBe('one file')
    expect(crewRequests()).toHaveLength(2)
  })

  it('shows /api rows after off/on until a new preview read publishes', async () => {
    await dashboardStore.dispatch(switchSlot(SLOT))
    await act(async () => {
      renderWithProviders(
        <Routes><Route path="/chat/:slug?" element={<ChatPage noUrlSync />} /></Routes>,
        { store: dashboardStore, route: '/chat' },
      )
    })
    await act(async () => { await vi.dynamicImportSettled() })
    expect(screen.getByText('one file [REDACTED]')).toBeInTheDocument()

    let started!: () => void
    let finish!: (response: Response) => void
    const requested = new Promise<void>(resolve => { started = resolve })
    const response = new Promise<Response>(resolve => { finish = resolve })
    itemsAnswer = () => { started(); return response }
    let refreshing: ReturnType<ReturnType<typeof refreshSlot>>
    await act(async () => {
      refreshing = dashboardStore.dispatch(refreshSlot(SLOT))
      await requested
    })
    act(() => {
      // React can batch both events without committing an off render.
      setPreviewFlag(PREVIEW_CREW_API_DATA, false)
      setPreviewFlag(PREVIEW_CREW_API_DATA, true)
    })
    expect(screen.getByText('one file')).toBeInTheDocument()
    expect(screen.queryByText('one file [REDACTED]')).not.toBeInTheDocument()

    await act(async () => {
      finish(HttpResponse.json({ data: CHANGED }))
      await refreshing
    })
    expect(screen.getByText('one file')).toBeInTheDocument()
    expect(screen.queryByText('one file [REDACTED]')).not.toBeInTheDocument()
    expect(crewRequests()).toHaveLength(2)

    itemsAnswer = () => HttpResponse.json({ data: [message('assistant', 'fresh item', T(3))] })
    await act(async () => { await dashboardStore.dispatch(refreshSlot(SLOT)) })
    expect(screen.getByText('fresh item')).toBeInTheDocument()
  })

  it('every other fetchSlotDetail caller reads /api only', async () => {
    await probeCrewChatId(SLOT)
    expect((await fetchSlotDetail(SLOT, 100)).messages).toEqual(ROWS)
    expect((await fetchSlotDetail(SLOT)).messages).toEqual(ROWS)
    expect(crewRequests()).toEqual([])
  })
})

describe('crew_api_data on: a drawn tool row finds its own row in the row indexes', () => {
  const edit = (id: string, ts: string, path: string): ChatMessage => ({
    role: 'tool', content: '🔧 fs_write', cls: '', ts,
    meta: { mid: id, tool_call_id: id, kind: 'edit', input: `--- ${path}\n+++ ${path}\n@@ -1,2 +1,2 @@\n keep\n-${id}\n+${id}!`, output: 'ok', done: true },
  })
  const shell = (id: string, ts: string, meta: Record<string, unknown>): ChatMessage =>
    ({ role: 'tool', content: 'Tool: shell', cls: '', ts, meta: { mid: `${id}-${ts}`, tool_call_id: id, tool_name: 'shell', done: true, ...meta } })
  const refused = (id: string, ts: string, reason: string): ChatMessage =>
    ({ role: 'tool', content: `Refused: shell — Blocked by security policy: ${reason}`, cls: '', ts, meta: { mid: `r-${id}`, tool_call_id: id } })

  /** The store the chat page holds once `items` are published for `rows`, and the drawn rows. */
  function published(rows: ChatMessage[], items: unknown[]) {
    const drawn = drawFromItems(rows, items as Parameters<typeof drawFromItems>[1], false)
    const crewItemsOverlay = drawn.flatMap((row, i) => (row === rows[i] ? [] : [[rows[i], row] as [ChatMessage, ChatMessage]]))
    const store = createTestStore({ chat: { messages: rows, toolLog: [], slotRunning: false, crewItemsOverlay } as unknown as RootState['chat'] })
    expect(crewItemsRows(rows, crewItemsOverlay)).toEqual(drawn)
    return { drawn, crewItemsOverlay, store }
  }

  it('a drawn edit follower folds into its drawn lead', () => {
    const rows = [ROWS[0], edit('e1', T(1), 'notes.md'), edit('e2', T(2), 'notes.md')]
    const { drawn, crewItemsOverlay, store } = published(rows, [
      call('e2', T(2), { name: 'fs_write', arguments: rows[2].meta!.input, output: 'ok, item' }),
      call('e1', T(1), { name: 'fs_write', arguments: rows[1].meta!.input, output: 'ok, item' }),
    ])
    expect(drawn[1]).not.toBe(rows[1])
    expect(drawn[2]).not.toBe(rows[2])
    const follower = renderWithProviders(<ToolCallLine message={drawn[2]} crewItemsOverlay={crewItemsOverlay} />, { store })
    expect(follower.container.innerHTML).toBe('')
    follower.unmount()
    const lead = renderWithProviders(<ToolCallLine message={drawn[1]} crewItemsOverlay={crewItemsOverlay} />, { store })
    expect(lead.container.querySelector('[data-testid="tool-diff-chip"]')?.textContent).toContain('2 edits')
    lead.unmount()
  })

  it('a drawn call that reused a refused call id shows no refusal', () => {
    const rows = [ROWS[0], shell('c1', T(1), { input: 'rm a.txt' }), refused('c1', T(1), 'no rm'), shell('c1', T(2), { input: 'ls', output: 'a.txt' })]
    const { drawn, crewItemsOverlay, store } = published(rows, [
      call('c1', T(1), { arguments: 'ls', output: 'a.txt, item', error: 'shell — Blocked by security policy: no rm' }),
    ])
    expect(drawn[3]).not.toBe(rows[3])
    const { container, unmount } = renderWithProviders(<ToolCallLine message={drawn[3]} crewItemsOverlay={crewItemsOverlay} />, { store })
    expect(container.querySelector('.text-warn')).toBeNull()
    expect(container.querySelector('.text-ok')).not.toBeNull()
    unmount()
  })

  it("the pill's refusal reason is the item's error", () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ toolCallsStartExpanded: true }))
    const rows = [ROWS[0], shell('c1', T(1), { input: 'rm a.txt' }), refused('c1', T(1), 'rule from /api')]
    const { drawn, crewItemsOverlay, store } = published(rows, [
      call('c1', T(1), { arguments: 'rm a.txt', error: 'shell — Blocked by security policy: rule from items' }),
    ])
    expect(drawn[1]).toBe(rows[1])
    expect(drawn[2]).not.toBe(rows[2])
    const { container, unmount } = renderWithProviders(<ToolCallLine message={drawn[1]} crewItemsOverlay={crewItemsOverlay} />, { store })
    expect(container.textContent).toContain('rule from items')
    expect(container.textContent).not.toContain('rule from /api')
    unmount()
  })

  it('a selected version with no ts of its own keeps its /api text', () => {
    const reply = (variants: ChatMessage['variants'], ts: string): ChatMessage =>
      ({ role: 'assistant', content: 'second', cls: '', ts, variants, variant_idx: 1, meta: { mid: 'a1' } })
    const legacy = [ROWS[0], reply([{ content: 'first', ts: T(3) }, { content: 'second' }], T(3))]
    expect(drawFromItems(legacy, [message('assistant', 'first', T(3))] as never, false)[1]).toBe(legacy[1])
    const own = [ROWS[0], reply([{ content: 'first', ts: T(3) }, { content: 'second', ts: T(4) }], T(4))]
    expect(drawFromItems(own, [message('assistant', 'second, item', T(4))] as never, false)[1].content).toBe('second, item')
  })
})

describe('crew_api_data on: fallbacks draw the /api page', () => {
  beforeEach(() => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] }))

  it('a late first probe keeps the /api page and does not start an items request', async () => {
    let land!: (response: Response) => void
    const response = new Promise<Response>(resolve => { land = resolve })
    probeBody = () => response
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    let done = false
    const page = fetchSlotDetail(SLOT, 100, { crewApi: true }).then(p => { done = true; return p })
    await vi.advanceTimersByTimeAsync(CREW_ITEMS_GRACE_MS - 1)
    const doneBeforeDeadline = done
    await vi.advanceTimersByTimeAsync(1)
    expect((await page).messages).toEqual(ROWS)
    const probe = probeCrewChatId(SLOT)
    land(HttpResponse.json({ crew_chat_id: CHAT }))
    expect(await probe).toBe(CHAT)
    expect(doneBeforeDeadline).toBe(false)
    expect(fetchSpy.mock.calls.map(([input]) => input)).toEqual([`/api/chat/slots/${SLOT}?limit=1&crew_chat_id=1`])
  })

  it.each([
    ['a teammate (no key)', () => HttpResponse.json(detail())],
    ['an incognito chat (null)', () => HttpResponse.json({ ...detail(), crew_chat_id: null })],
    ['a refused probe, even one that names an id', () => HttpResponse.json({ error: 'owner only', crew_chat_id: CHAT }, { status: 403 })],
  ])('%s: no items request at all', async (_name, probe) => {
    probeBody = probe
    expect(await probeCrewChatId(SLOT)).toBeNull()
    const page = await fetchDrawnPage()
    expect(page.messages).toEqual(ROWS)
    expect(crewRequests()).toEqual([])
  })

  it('aborts a stalled shared probe at its own deadline and retries on the next page read', async () => {
    let release!: (response: Response) => void
    const stalled = new Promise<Response>(resolve => { release = resolve })
    probeBody = () => stalled
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    try {
      const first = fetchDrawnPage()
      await vi.advanceTimersByTimeAsync(CREW_ITEMS_GRACE_MS)
      expect((await first).crewItems).toBeUndefined()
      const path = `/api/chat/slots/${SLOT}?limit=1&crew_chat_id=1`
      const signal = fetchSpy.mock.calls.find(([input]) => input === path)?.[1]?.signal
      expect(signal?.aborted).toBe(false)
      await vi.advanceTimersByTimeAsync(CREW_CHAT_ID_PROBE_TIMEOUT_MS - CREW_ITEMS_GRACE_MS)
      expect(signal?.aborted).toBe(true)

      probeBody = () => HttpResponse.json({ crew_chat_id: CHAT })
      const next = await fetchDrawnPage()
      expect(log.filter(url => url === path)).toHaveLength(2)
      expect(next.messages[4].content).toBe('one file [REDACTED]')
    } finally {
      release(HttpResponse.json({ crew_chat_id: 'chat_stale' }))
    }
  })

  it('an items 404 forgets the old chat id and the next read uses a fresh id', async () => {
    itemsAnswer = () => HttpResponse.json({}, { status: 404 })
    const first = await fetchDrawnPage()
    expect(first.crewItems).toBeUndefined()
    expect(first.messages).toEqual(ROWS)
    probeBody = () => HttpResponse.json({ crew_chat_id: 'chat_new' })
    itemsAnswer = () => HttpResponse.json({ data: CHANGED })
    expect((await fetchDrawnPage()).messages[4].content).toBe('one file [REDACTED]')
    expect(log.filter(url => url.startsWith('/api/'))).toHaveLength(2)
    expect(crewRequests()).toEqual([
      `/v1/crew/chats/${CHAT}/items?order=desc&limit=100`,
      '/v1/crew/chats/chat_new/items?order=desc&limit=100',
    ])
  })

  it('a null chat id is probed again on the next page read', async () => {
    probeBody = () => HttpResponse.json({ crew_chat_id: null })
    expect((await fetchDrawnPage()).messages).toEqual(ROWS)
    probeBody = () => HttpResponse.json({ crew_chat_id: CHAT })
    const page = await fetchDrawnPage()
    expect(page.messages[4].content).toBe('one file [REDACTED]')
    expect(log.filter(path => path.startsWith('/api/'))).toHaveLength(2)
  })

  it('a caller reset clears cached ids and discards pending probes from the old caller', async () => {
    expect(await probeCrewChatId(SLOT)).toBe(CHAT)
    let land!: (response: Response) => void
    const response = new Promise<Response>(resolve => { land = resolve })
    probeBody = () => response
    const stale = probeCrewChatId('slot-2')
    __resetAuthRecoveryStateForTests()
    land(HttpResponse.json({ crew_chat_id: CHAT }))
    expect(await stale).toBeNull()
    probeBody = () => HttpResponse.json({ crew_chat_id: null })
    expect(await probeCrewChatId(SLOT)).toBeNull()
    expect(await probeCrewChatId('slot-2')).toBeNull()
  })

  it.each([
    ['a 500', () => HttpResponse.json({}, { status: 500 })],
    ['a network error', () => HttpResponse.error()],
  ])('a probe that fails with %s is tried again on the next read', async (_name, failing) => {
    probeBody = failing
    expect(await probeCrewChatId(SLOT)).toBeNull()
    probeBody = () => HttpResponse.json({ ...detail(), crew_chat_id: CHAT })
    expect(await probeCrewChatId(SLOT)).toBe(CHAT)
  })

  it('a look-preview frame: no probe and no items request', async () => {
    window.history.replaceState(null, '', '/chat?look-preview=1')
    try {
      expect(await probeCrewChatId(SLOT)).toBeNull()
      const page = await fetchDrawnPage()
      expect(page.messages).toEqual(ROWS)
      expect(log).toEqual([])
    } finally {
      window.history.replaceState(null, '', '/')
    }
  })

  it.each([
    ['403', () => HttpResponse.json({ error: { code: 'owner_only' } }, { status: 403 })],
    ['404', () => HttpResponse.json({ error: { code: 'not_found' } }, { status: 404 })],
    ['409 chat_busy', () => HttpResponse.json({ error: { code: 'chat_busy' } }, { status: 409 })],
    ['500', () => HttpResponse.json({}, { status: 500 })],
    ['500 whose body holds a list', () => HttpResponse.json({ object: 'list', data: CHANGED }, { status: 500 })],
    ['a body that is not a list', () => HttpResponse.json({ data: 'x' })],
    ['a network error', () => HttpResponse.error()],
  ])('items %s: the /api page as it came', async (_name, answer) => {
    itemsAnswer = answer
    await probeCrewChatId(SLOT)
    const page = await fetchDrawnPage()
    expect(crewRequests()).toHaveLength(1)
    page.messages.forEach((r, i) => expect(r).toBe(ROWS[i]))
  })

  it(`items later than ${CREW_ITEMS_GRACE_MS} ms past the /api page: the /api page, the read aborted`, async () => {
    await probeCrewChatId(SLOT)
    const abort = vi.spyOn(AbortController.prototype, 'abort')
    let land: () => void = () => {}
    itemsAnswer = () => new Promise<Response>(resolve => { land = () => resolve(HttpResponse.json({ object: 'list', data: CHANGED })) })
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    let done = false
    const pending = fetchSlotDetail(SLOT, 100, { crewApi: true }).then(p => { done = true; return p })
    await vi.advanceTimersByTimeAsync(CREW_ITEMS_GRACE_MS - 1)
    expect(done).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    const page = await pending
    expect(abort).toHaveBeenCalledTimes(1)
    page.messages.forEach((r, i) => expect(r).toBe(ROWS[i]))
    land()
  })
})

describe('App Kit ChatEmbed', () => {
  it('sends no /v1/ request with the preview on', async () => {
    mockAppGet.mockResolvedValue(detail())
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { unmount } = render(React.createElement(QueryClientProvider, { client }, <ChatEmbed slotKey={SLOT} />))
    await waitFor(() => expect(mockAppGet).toHaveBeenCalled())
    expect(mockAppGet.mock.calls.every(([path]) => !String(path).startsWith('/v1/'))).toBe(true)
    expect(crewRequests()).toEqual([])
    unmount()
    client.clear()
  })
})
