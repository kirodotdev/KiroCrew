/**
 * A closed chat opens from ONE answer (`POST .../resume`), and nothing reads the
 * chat again until its next turn ends. The gateway builds that answer at one
 * instant; a row written after it (another device's message, its reply, a cron
 * row) comes over the socket only, and on a slow link the small frame overtakes
 * the large answer. Whichever arrives first, the chat shows its transcript with
 * the newest row at the bottom, each row once.
 *
 * The real `resumeFromHistory` thunk runs against a deferred `api.resumeChatSlot`,
 * and the frames go through `sseChatMessage`, as the WebSocket hook sends them.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import type { ChatSlot } from '../types'

const mocks = vi.hoisted(() => ({ resumeChatSlot: vi.fn() }))
vi.mock('../api/client', async () => {
  const { ApiError } = await import('../api/apiError')
  return {
    SEARCH_MIN_CHARS: 2,
    ApiError,
    api: new Proxy(mocks as Record<string, unknown>, {
      get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue([])),
    }),
  }
})

import { store } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import { clearSlotCache, clearSlotState, resumeFromHistory, setActiveSlot, sseChatMessage } from '../store/chatSlice'

const LEFT = 'chat-order-left'
const OPENED = 'chat-order-opened'

const at = (n: number) => new Date(Date.UTC(2026, 11, 6, 0, n)).toISOString()
/** Row *n* of the chat: an even one asks, an odd one answers. */
const row = (n: number) => ({ role: n % 2 ? 'assistant' : 'user', content: `row ${n}`, ts: at(n), cls: '', meta: { mid: `m${n}` } })
const rows = (from: number, to: number) => Array.from({ length: to - from }, (_, i) => row(from + i))
const slot = (key: string): ChatSlot => ({ key, title: key, messages: 2, running: false, folder_id: '' })

let land: (v: unknown) => void
const answer = (from: number, to: number) =>
  ({ ok: true, key: OPENED, mode: 'orchestrator', has_more: from > 0, next_before: from, total: to, messages: rows(from, to), queue: [] })
const frame = (n: number) => store.dispatch(sseChatMessage({ slot: OPENED, ...row(n) }))
const shown = () => store.getState().chat.messages.map(m => m.content)
const contents = (from: number, to: number) => rows(from, to).map(r => r.content)
const open = () => store.dispatch(resumeFromHistory({ key: `dashboard_${OPENED}`, title: OPENED }))

beforeEach(() => {
  mocks.resumeChatSlot.mockReset()
  mocks.resumeChatSlot.mockImplementation(() => new Promise(r => { land = r }))
  store.dispatch(sseSlots([slot(LEFT)]))
  store.dispatch(setActiveSlot(LEFT))
})
afterEach(() => {
  store.dispatch(setActiveSlot(null))
  store.dispatch(clearSlotState())
  store.dispatch(clearSlotCache(OPENED))
  store.dispatch(sseSlots([]))
})

describe('a closed chat opens on its transcript whichever arrives first', () => {
  it('keeps the rows the socket brought before the answer, below the page', async () => {
    const opened = open()
    frame(300)
    frame(301)
    land(answer(100, 300))
    await opened
    expect(shown()).toEqual(contents(100, 302))
  })

  it('adds the rows the socket brings after the answer below the page', async () => {
    const opened = open()
    land(answer(100, 300))
    await opened
    frame(300)
    frame(301)
    expect(shown()).toEqual(contents(100, 302))
  })

  it.each(['before', 'after'])('shows a row the answer also carries once, its frame %s the answer', async order => {
    const opened = open()
    if (order === 'before') frame(299)
    land(answer(100, 300))
    await opened
    if (order === 'after') frame(299)
    expect(shown()).toEqual(contents(100, 300))
  })

  /** The answer of a chat that is running: under row 300, the prompt, the first part of its reply. */
  const midReply = () => {
    const page = answer(100, 301)
    return { ...page, running: true, messages: [...page.messages, { role: 'streaming', content: 'row 3', ts: at(301), cls: 'msg msg-a' }] }
  }

  it('shows a reply that ended before the answer once, not the part the answer has of it too', async () => {
    const opened = open()
    frame(301)
    land(midReply())
    await opened
    expect(shown()).toEqual(contents(100, 302))
  })

  it('keeps the part the answer has of a reply that no later row finishes', async () => {
    const opened = open()
    frame(302)
    land(midReply())
    await opened
    expect(shown()).toEqual([...contents(100, 301), 'row 3', 'row 302'])
  })

  it('leaves out rows the tab held before the open, which the page does not reach', async () => {
    // A copy cached from an earlier visit: older than the page, or dropped by the server since.
    frame(5)
    frame(7)
    const opened = open()
    frame(301)
    land(answer(100, 300))
    await opened
    expect(shown()).toEqual([...contents(100, 300), 'row 301'])
  })
})
