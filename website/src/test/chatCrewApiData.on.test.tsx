/**
 * The chat page's Crew API check with the `crew_api_data` preview on.
 *
 * The page is always the `/api` page: `fetchSlotDetail` returns it whatever the
 * Crew API answers. The chat switch also reads the chat's items (once the chat id
 * is known) and lines them up with the rows once they land; the page never waits
 * for them. A teammate, an incognito chat, a refused items read, and every caller
 * but the chat switch read `/api` only.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import React from 'react'
import { render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../api/client'
import { PREVIEW_CREW_API_DATA, setPreviewFlag } from '../utils/previewFlags'
import { fetchSlotDetail, normalizeSlotDetail } from '../store/chat/wire'
import { crewApiOverlayCounters } from '../store/chat/crewApiOverlay'
import { probeCrewChatId } from '../api/client/chatCrewApi'
import { refreshSlot, switchSlot } from '../store/chatSlice'
import { createTestStore } from './helpers'

const mockAppGet = vi.fn()
vi.mock('../app-sdk/index', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../app-sdk/index')>()),
  useAppApi: () => ({ get: mockAppGet, post: vi.fn() }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))

import ChatEmbed from '../app-sdk/ChatEmbed'

const SLOT = 'slot-1'
const CHAT = 'chat_abc'
const PROBE = `/api/chat/slots/${SLOT}?limit=1&crew_chat_id=1`
const ITEMS = `/v1/crew/chats/${CHAT}/items?order=desc&limit=100`

const ROWS = [
  { role: 'user', content: 'list files', cls: '', ts: '2026-12-17T00:00:00Z', meta: { mid: 'u1' } },
  { role: 'tool', content: 'Tool: shell', cls: '', ts: '2026-12-17T00:00:01Z', meta: { mid: 't1', tool_call_id: 'c1', tool_name: 'shell', input: 'ls', output: 'a' } },
  { role: 'assistant', content: 'one file', cls: '', ts: '2026-12-17T00:00:02Z', meta: { mid: 'a1' } },
]
const DETAIL = { messages: ROWS, running: false, has_more: false, total: 3, queue: [] }
const ITEMS_BODY = {
  object: 'list',
  data: [
    { type: 'message', role: 'assistant', status: 'completed', content: [{ type: 'output_text', text: 'one file' }] },
    { type: 'mcp_call', server_label: 'builtin', name: 'shell', arguments: 'ls', output: 'a', error: null },
    { type: 'message', role: 'user', status: 'completed', content: [{ type: 'input_text', text: 'list files' }] },
  ],
  has_more: false,
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

const fetchMock = vi.fn()
const urls = () => fetchMock.mock.calls.map(([url]) => String(url))

/** The Crew API answers: the probe and the items. */
let answer: (url: string, init?: RequestInit) => Promise<Response>

beforeEach(() => {
  vi.setSystemTime(new Date('2026-12-17T12:00:00Z'))
  localStorage.clear()
  setPreviewFlag(PREVIEW_CREW_API_DATA, true)
  vi.spyOn(api, 'chatSlotDetail').mockResolvedValue(DETAIL as never)
  answer = async (url) => {
    if (url === PROBE) return json({ ...DETAIL, crew_chat_id: CHAT })
    if (url === ITEMS) return json(ITEMS_BODY)
    return json({}, 404)
  }
  fetchMock.mockReset()
  fetchMock.mockImplementation((url: string, init?: RequestInit) => answer(String(url), init))
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  localStorage.clear()
})

describe('fetchSlotDetail on the chat switch', () => {
  it('a first visit probes in the background and reads no items', async () => {
    const page = await fetchSlotDetail(SLOT, 100, { crewApi: true })
    expect(page.messages).toEqual(DETAIL.messages)
    await waitFor(() => expect(urls()).toEqual([PROBE]))
  })

  it('a known chat reads the items beside the page and lines them up', async () => {
    await probeCrewChatId(SLOT)
    const page = await fetchSlotDetail(SLOT, 100, { crewApi: true })
    expect(urls()).toEqual([PROBE, ITEMS])
    const off = normalizeSlotDetail(SLOT, DETAIL, true)
    expect(page.messages).toEqual(off.messages)
    expect(page.messages[0]).toBe(DETAIL.messages[0])
    await waitFor(() => expect(crewApiOverlayCounters()).toEqual({ pages: 1, rows: 3, text: 0, tool: 0, structure: 0 }))
  })

  it('a text that differs keeps the /api text and is counted', async () => {
    answer = async (url) => url === PROBE
      ? json({ crew_chat_id: CHAT })
      : json({ ...ITEMS_BODY, data: [{ ...ITEMS_BODY.data[0], content: [{ text: 'one file, edited' }] }, ...ITEMS_BODY.data.slice(1)] })
    await probeCrewChatId(SLOT)
    const page = await fetchSlotDetail(SLOT, 100, { crewApi: true })
    expect(page.messages[2].content).toBe('one file')
    await waitFor(() => expect(crewApiOverlayCounters()).toMatchObject({ rows: 2, text: 1, structure: 0 }))
  })

  it.each([
    ['a teammate (no key)', () => json(DETAIL)],
    ['an incognito chat (null)', () => json({ ...DETAIL, crew_chat_id: null })],
    ['a refused probe (403 owner_only)', () => json({ error: 'owner only', code: 'owner_only' }, 403)],
  ])('%s: no items request at all', async (_name, probe) => {
    answer = async (url) => (url === PROBE ? probe() : json(ITEMS_BODY))
    expect(await probeCrewChatId(SLOT)).toBeNull()
    const page = await fetchSlotDetail(SLOT, 100, { crewApi: true })
    expect(page.messages).toEqual(DETAIL.messages)
    expect(urls()).toEqual([PROBE])
  })

  it.each([
    ['409 chat_busy', () => json({ error: { code: 'chat_busy' } }, 409)],
    ['404', () => json({ error: { code: 'not_found' } }, 404)],
    ['500', () => json({}, 500)],
    ['a network error', () => Promise.reject(new TypeError('Failed to fetch'))],
  ])('items %s: the /api page as returned, nothing counted', async (_name, items) => {
    answer = async (url) => (url === PROBE ? json({ crew_chat_id: CHAT }) : items())
    await probeCrewChatId(SLOT)
    const page = await fetchSlotDetail(SLOT, 100, { crewApi: true })
    expect(page.messages).toEqual(DETAIL.messages)
    await waitFor(() => expect(urls()).toEqual([PROBE, ITEMS]))
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(crewApiOverlayCounters()).toEqual({ pages: 0, rows: 0, text: 0, tool: 0, structure: 0 })
  })

  it('the switch resolves before a slow items read does, and the check runs when it lands', async () => {
    await probeCrewChatId(SLOT)
    let land: (r: Response) => void = () => {}
    answer = async (url) => (url === PROBE ? json({ crew_chat_id: CHAT }) : new Promise<Response>((resolve) => { land = resolve }))
    const page = await fetchSlotDetail(SLOT, 100, { crewApi: true })
    expect(page.messages).toEqual(DETAIL.messages)
    expect(urls()).toEqual([PROBE, ITEMS])
    expect(crewApiOverlayCounters().pages).toBe(0)
    land(json(ITEMS_BODY))
    await waitFor(() => expect(crewApiOverlayCounters()).toEqual({ pages: 1, rows: 3, text: 0, tool: 0, structure: 0 }))
  })

  it('every other caller reads /api only', async () => {
    await probeCrewChatId(SLOT)
    await fetchSlotDetail(SLOT, 100)
    await fetchSlotDetail(SLOT)
    expect(urls()).toEqual([PROBE])
  })

  it('switchSlot reads the items; refreshSlot does not', async () => {
    await probeCrewChatId(SLOT)
    const store = createTestStore()
    await store.dispatch(switchSlot(SLOT))
    expect(urls()).toEqual([PROBE, ITEMS])
    await store.dispatch(refreshSlot(SLOT))
    expect(urls()).toEqual([PROBE, ITEMS])
  })
})

describe('App Kit ChatEmbed', () => {
  it('sends no /v1/ request with the preview on', async () => {
    mockAppGet.mockResolvedValue(DETAIL)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { unmount } = render(React.createElement(QueryClientProvider, { client }, <ChatEmbed slotKey={SLOT} />))
    await waitFor(() => expect(mockAppGet).toHaveBeenCalled())
    expect(mockAppGet.mock.calls.every(([path]) => !String(path).startsWith('/v1/'))).toBe(true)
    expect(urls().filter(u => u.startsWith('/v1/'))).toEqual([])
    unmount()
    client.clear()
  })
})
