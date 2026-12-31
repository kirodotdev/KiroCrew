/**
 * ChatEmbed's live region when a turn started elsewhere reaches an embed that
 * opened on an empty transcript: the poll that brings the first row can bring
 * the approval that turn is waiting on, and that approval is spoken (#43169).
 * An approval already waiting in the page the embed opens on stays silent, and
 * the first read after a remount speaks only the newest row it adds to a
 * cached page, and a batch after it is spoken whole. A superseded steer is
 * spoken once, whether its successor arrives with it, after it, or as the
 * newest row, and one the opened page held unspoken is spoken by its successor.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act } from '@testing-library/react'
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import type { ChatMessage } from '../types'
import { resetEmbedRecoveryForTests } from '../app-sdk/embedSendRecovery'

const mockGet = vi.fn()

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: (p: string, ...a: unknown[]) => (p.endsWith('/question') ? Promise.resolve({ pending: [] }) : mockGet(p, ...a)), post: vi.fn() }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))

vi.mock('../app-sdk/ChatMessageList', () => ({
  default: React.forwardRef(function MockList(
    { messages, transcript }: { messages: ChatMessage[]; transcript?: { announcement?: string } },
    ref: React.Ref<unknown>,
  ) {
    React.useImperativeHandle(ref, () => ({ scrollToBottom: vi.fn() }), [])
    return <div data-testid="chat-message-list" data-rows={messages.length} data-announcement={transcript?.announcement ?? ''} />
  }),
}))

import ChatEmbed, { EMBED_PAGE_LIMIT } from '../app-sdk/ChatEmbed'

const EMPTY_PAGE = { messages: [], running: false, title: 'Demo', has_more: false }
const WAITING_PAGE = {
  messages: [
    { role: 'user', content: 'ship it', ts: 1, meta: { mid: 'u1' } },
    { role: 'permission', content: '[agent] npm publish', ts: 2, meta: { mid: 'p1', approval_id: 'a1' } },
  ],
  running: true,
  title: 'Demo',
  has_more: false,
}

let queryClient: QueryClient

async function mount() {
  await act(async () => {
    render(
      <QueryClientProvider client={queryClient}>
        <ChatEmbed slotKey="slot-1" />
      </QueryClientProvider>,
    )
  })
  await act(async () => { await vi.advanceTimersByTimeAsync(100) })
}

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const list = () => screen.getByTestId('chat-message-list')

beforeEach(() => {
  vi.clearAllMocks()
  resetEmbedRecoveryForTests()
  Element.prototype.scrollIntoView = vi.fn()
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-11-26T12:00:00Z'))
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(() => {
  queryClient.clear()
  vi.useRealTimers()
})

describe('ChatEmbed approval with the first row', () => {
  it('speaks an approval that arrives with the first row of an embed that opened empty', async () => {
    mockGet.mockResolvedValueOnce(EMPTY_PAGE).mockResolvedValue(WAITING_PAGE)
    await mount()
    expect(list().dataset.rows).toBe('0')
    // The idle cadence is five seconds.
    await advance(5000)
    expect(list().dataset.rows).toBe('2')
    expect(list().dataset.announcement).toBe('Kiro Crew is waiting for your approval: npm publish')
  })

  it('speaks only the newest row the first read after a remount adds to a cached page', async () => {
    const cached = { ...EMPTY_PAGE, messages: [{ role: 'user', content: 'ship it', ts: 1, meta: { mid: 'u1' } }, { role: 'assistant', content: 'Shipping.', ts: 2, meta: { mid: 'a1' } }] }
    const cron = { role: 'inject', content: '[Cron notification from "standup"]\nstand-up in 5 minutes\n[End of cron notification]', ts: 3, meta: { mid: 'i1', cronLabel: 'standup' } }
    queryClient.setQueryData(['app-sdk-embed', 'slot-1', EMBED_PAGE_LIMIT], cached)
    mockGet.mockResolvedValue({ ...cached, messages: [...cached.messages, cron, { role: 'assistant', content: 'Noted.', ts: 4, meta: { mid: 'a2' } }] })
    await mount()
    expect(list().dataset.rows).toBe('4')
    await advance(1000)
    expect(list().dataset.announcement).toBe('Kiro Crew: Noted.')
  })

  it('speaks a superseded steer once when its successor arrives in the same read', async () => {
    const relay = { senderKey: 'dashboard:other', via: 'session_send' }
    const opened = { ...EMPTY_PAGE, messages: [{ role: 'user', content: 'ship it', ts: 1, meta: { mid: 'u1' } }, { role: 'assistant', content: 'Shipping.', ts: 2, meta: { mid: 'a1' } }] }
    const superseded = { role: 'user', content: 'also tag it', ts: 3, meta: { mid: 's1', steer: true, steerState: 'superseded', supersededBy: 'u2', relay } }
    const successor = { role: 'user', content: 'also tag it', ts: 4, meta: { mid: 'u2', relay } }
    mockGet.mockResolvedValueOnce(opened).mockResolvedValue({ ...opened, messages: [...opened.messages, superseded, successor, { role: 'assistant', content: 'Tagged.', ts: 5, meta: { mid: 'a2' } }] })
    await mount()
    // The idle cadence is five seconds.
    await advance(5000)
    expect(list().dataset.rows).toBe('5')
    expect(list().dataset.announcement).toBe('From another chat: also tag it\nKiro Crew: Tagged.')
  })

  it('speaks a batch after a remount whose first read added nothing', async () => {
    const cached = { ...EMPTY_PAGE, messages: [{ role: 'assistant', content: 'Shipping.', ts: 2, meta: { mid: 'a1' } }] }
    const cron = { role: 'inject', content: '[Cron notification from "standup"]\nstand-up in 5 minutes\n[End of cron notification]', ts: 3, meta: { mid: 'i1', cronLabel: 'standup' } }
    queryClient.setQueryData(['app-sdk-embed', 'slot-1', EMBED_PAGE_LIMIT], cached)
    mockGet.mockResolvedValueOnce(cached).mockResolvedValue({ ...cached, messages: [...cached.messages, cron, { role: 'assistant', content: 'Noted.', ts: 4, meta: { mid: 'a2' } }] })
    await mount()
    expect(list().dataset.announcement).toBe('')
    // The idle cadence is five seconds.
    await advance(5000)
    expect(list().dataset.announcement).toBe('standup: stand-up in 5 minutes\nKiro Crew: Noted.')
  })

  it('does not speak a steer again when its successor arrives after it was heard', async () => {
    const relay = { senderKey: 'dashboard:other', via: 'session_send' }
    const opened = { ...EMPTY_PAGE, messages: [{ role: 'user', content: 'ship it', ts: 1, meta: { mid: 'u1' } }, { role: 'assistant', content: 'Shipping.', ts: 2, meta: { mid: 'a1' } }] }
    const steer = { role: 'user', content: 'also tag it', ts: 3, meta: { mid: 's1', steer: true, relay } }
    const working = { role: 'assistant', content: 'Working.', ts: 4, meta: { mid: 'a2' } }
    const later = [{ ...steer, meta: { ...steer.meta, steerState: 'superseded', supersededBy: 'u2' } }, working, { role: 'user', content: 'also tag it', ts: 5, meta: { mid: 'u2', relay } }, { role: 'assistant', content: 'Tagged.', ts: 6, meta: { mid: 'a3' } }]
    mockGet.mockResolvedValueOnce(opened).mockResolvedValueOnce({ ...opened, messages: [...opened.messages, steer, working] }).mockResolvedValue({ ...opened, messages: [...opened.messages, ...later] })
    await mount()
    // The idle cadence is five seconds.
    await advance(5000)
    expect(list().dataset.announcement).toBe('From another chat: also tag it\nKiro Crew: Working.')
    await advance(5000)
    expect(list().dataset.announcement).toBe('Kiro Crew: Tagged.')
  })

  it('does not speak a steer again when its successor arrives as the newest row', async () => {
    const relay = { senderKey: 'dashboard:other', via: 'session_send' }
    const opened = { ...EMPTY_PAGE, messages: [{ role: 'user', content: 'ship it', ts: 1, meta: { mid: 'u1' } }, { role: 'assistant', content: 'Shipping.', ts: 2, meta: { mid: 'a1' } }] }
    const steer = { role: 'user', content: 'also tag it', ts: 3, meta: { mid: 's1', steer: true, relay } }
    const working = { role: 'assistant', content: 'Working.', ts: 4, meta: { mid: 'a2' } }
    const later = [{ ...steer, meta: { ...steer.meta, steerState: 'superseded', supersededBy: 'u2' } }, working, { role: 'user', content: 'also tag it', ts: 5, meta: { mid: 'u2', relay } }]
    mockGet.mockResolvedValueOnce(opened).mockResolvedValueOnce({ ...opened, messages: [...opened.messages, steer, working] }).mockResolvedValue({ ...opened, messages: [...opened.messages, ...later] })
    await mount()
    // The idle cadence is five seconds.
    await advance(5000)
    expect(list().dataset.announcement).toBe('From another chat: also tag it\nKiro Crew: Working.')
    // The hold ends as the next read lands; nothing new is said over it.
    await advance(5000)
    expect(list().dataset.announcement).toBe('')
  })

  it('speaks the successor of a steer the opened page held but never spoke', async () => {
    const relay = { senderKey: 'dashboard:other', via: 'session_send' }
    const steer = { role: 'user', content: 'also tag it', ts: 3, meta: { mid: 's1', steer: true, relay } }
    const opened = { ...EMPTY_PAGE, messages: [{ role: 'user', content: 'ship it', ts: 1, meta: { mid: 'u1' } }, { role: 'assistant', content: 'Shipping.', ts: 2, meta: { mid: 'a1' } }, steer] }
    const later = [...opened.messages.slice(0, 2), { ...steer, meta: { ...steer.meta, steerState: 'superseded', supersededBy: 'u2' } }, { role: 'user', content: 'also tag it', ts: 5, meta: { mid: 'u2', relay } }]
    mockGet.mockResolvedValueOnce(opened).mockResolvedValue({ ...opened, messages: later })
    await mount()
    expect(list().dataset.announcement).toBe('')
    // The idle cadence is five seconds.
    await advance(5000)
    expect(list().dataset.announcement).toBe('From another chat: also tag it')
  })

  it('stays silent for an approval already waiting in the page the embed opens on', async () => {
    mockGet.mockResolvedValue(WAITING_PAGE)
    await mount()
    expect(list().dataset.rows).toBe('2')
    await advance(1000)
    expect(list().dataset.announcement).toBe('')
  })
})
