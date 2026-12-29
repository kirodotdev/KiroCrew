/**
 * The chat page with the `crew_api_data` preview off (the default).
 *
 * Off is the page as it is on `main`: the chat switch, the slot refresh and the
 * background warm send only their slot-detail reads, never a Crew API request, never
 * the `crew_chat_id` probe; `fetchSlotDetail` returns the normalized `/api` page,
 * and the transcript draws the same DOM from it.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, act } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import type { ChatMessage } from '../types'
import { fetchSlotDetail, normalizeSlotDetail, refreshSlot, switchSlot, warmSlotCache } from '../store/chatSlice'
import { PREVIEW_CREW_API_DATA, readPreviewFlag } from '../utils/previewFlags'
import ChatMessageList from '../app-sdk/ChatMessageList'
import { createTestStore } from './helpers'

const SLOT = 'slot-1'

/** A page with a tool call and its approval, a refused call, a notice, a queue row
 *  and a variant. */
const DETAIL = {
  messages: [
    { role: 'user', content: 'list files', cls: '', ts: '2026-12-17T00:00:00Z', meta: { mid: 'u1' } },
    { role: 'permission', content: '', cls: '', ts: '2026-12-17T00:00:01Z', meta: { mid: 'p1', approval_id: 'ap1', tool_call_id: 'c1', tool_input: 'ls', decision: 'approved' } },
    { role: 'tool', content: 'Tool: shell', cls: '', ts: '2026-12-17T00:00:02Z', meta: { mid: 't1', tool_call_id: 'c1', tool_name: 'shell', input: 'ls', output: 'a.txt', done: true } },
    { role: 'tool', content: 'Approved: shell', cls: '', ts: '2026-12-17T00:00:02Z', meta: { mid: 't2', tool_call_id: 'c1' } },
    { role: 'tool', content: 'Tool: shell', cls: '', ts: '2026-12-17T00:00:03Z', meta: { mid: 't3', tool_call_id: 'c2', tool_name: 'shell', input: 'rm a.txt', done: true } },
    { role: 'tool', content: 'Refused: shell — not allowed', cls: '', ts: '2026-12-17T00:00:03Z', meta: { mid: 't4', tool_call_id: 'c2' } },
    { role: 'system', content: 'Context compacted.', cls: 'msg-notice', ts: '2026-12-17T00:00:04Z', meta: { mid: 'n1', notice: true } },
    {
      role: 'assistant', content: 'one file', cls: '', ts: '2026-12-17T00:00:05Z', meta: { mid: 'a1' },
      variants: [{ content: 'a single file', ts: '2026-12-17T00:00:04Z' }, { content: 'one file', ts: '2026-12-17T00:00:05Z' }], variant_idx: 1,
    },
  ],
  running: false,
  has_more: false,
  total: 8,
  queue: [{ id: 'q1', content: 'and the dirs?', meta: {} }],
}

/** Every request the page sent, as path and query, in order (the MSW request log). */
let log: string[] = []
const crewApiRequests = () => log.filter(u => u.startsWith('/v1/') || u.includes('crew_chat_id'))

beforeEach(() => {
  vi.setSystemTime(new Date('2026-12-17T12:00:00Z'))
  localStorage.clear()
  log = []
  server.events.on('request:start', ({ request }) => {
    const url = new URL(request.url)
    log.push(url.pathname + url.search)
  })
  server.use(
    http.get('/api/chat/slots/:slot', () => HttpResponse.json(DETAIL, { headers: { etag: '"e1"' } })),
    http.get('/v1/crew/chats/:id/items', () => HttpResponse.json({ object: 'list', data: [], has_more: false })),
  )
})

afterEach(() => {
  server.events.removeAllListeners()
  vi.useRealTimers()
  vi.restoreAllMocks()
  localStorage.clear()
})

describe('crew_api_data off: requests', () => {
  it('is off by default', () => {
    expect(readPreviewFlag(PREVIEW_CREW_API_DATA)).toBe(false)
  })

  it('switchSlot, refreshSlot and warmSlotCache send only their slot-detail reads', async () => {
    const store = createTestStore()
    await store.dispatch(switchSlot(SLOT))
    await store.dispatch(refreshSlot(SLOT))
    await store.dispatch(warmSlotCache('slot-2') as never)
    await act(async () => { await Promise.resolve() })
    const slotReads = log.filter(u => u.startsWith('/api/chat/slots/'))
    expect(slotReads.length).toBeGreaterThanOrEqual(3)
    for (const url of slotReads) {
      expect(url.startsWith(`/api/chat/slots/${SLOT}?`) || url.startsWith('/api/chat/slots/slot-2?')).toBe(true)
    }
    expect(crewApiRequests()).toEqual([])
  })

  it("fetchSlotDetail with the chat switch's option sends one slot-detail read and nothing else", async () => {
    await fetchSlotDetail(SLOT, 100, { crewApi: true })
    await act(async () => { await Promise.resolve() })
    expect(log).toHaveLength(1)
    expect(log[0]).toMatch(new RegExp(`^/api/chat/slots/${SLOT}\\?`))
  })
})

describe('crew_api_data off: the page', () => {
  it('fetchSlotDetail returns the normalized /api page', async () => {
    const page = await fetchSlotDetail(SLOT, 100, { crewApi: true })
    const plain = normalizeSlotDetail(SLOT, DETAIL, true)
    expect(page.messages).toEqual(plain.messages)
    expect({ ...page, readStartedAt: 0 }).toEqual({ ...plain, readStartedAt: 0 })
    expect(page.queue.map(q => q.content)).toEqual(['and the dirs?'])
  })

  it('the transcript draws the same DOM as from the plain page', async () => {
    const page = await fetchSlotDetail(SLOT, 100, { crewApi: true })
    const plain = normalizeSlotDetail(SLOT, DETAIL, true)
    const draw = (messages: ChatMessage[]) => {
      const { container, unmount } = render(
        <ChatMessageList messages={messages} running={false} transcript={{ sessionId: 'test:crew-api-off' }} />,
      )
      const html = container.innerHTML
      unmount()
      return html
    }
    const off = draw(page.messages)
    expect(off).toContain('one file')
    expect(off).toBe(draw(plain.messages))
  })
})
