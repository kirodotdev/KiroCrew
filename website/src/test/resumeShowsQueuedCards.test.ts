/**
 * A history resume answers with the chat's rows AND its queued cards (`queue`:
 * the same wire field slot detail serves; a revived chat's restored cards wait
 * for a person, an open chat's live ones wait for its turn). The reducer used
 * to take the rows and drop the cards, so a revived chat showed none of the
 * cards the gateway still held, and a chat resumed while it was already on
 * screen lost the queued bubbles it showed, until the next slot read.
 *
 * The real `resumeFromHistory` thunk runs against a stubbed
 * `api.resumeChatSlot`, answering what `api_chat_slot_resume` sends.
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
import { appendMessage, appendQueuedMessage, clearSlotState, resumeFromHistory, setActiveSlot } from '../store/chatSlice'

const REVIVED = 'chat-resume-queue-revived'
const OPEN = 'chat-resume-queue-open'
const OTHER = 'chat-resume-queue-other'

const slot = (key: string): ChatSlot => ({ key, title: key, messages: 2, running: false, folder_id: '' })
const row = (role: string, content: string, ts: string) => ({ role, content, ts })
/** What `api_chat_slot_resume` sends in `queue`: `queue_view`'s `{id, content, meta}`. */
const card = (id: string, content: string, meta?: Record<string, unknown>) => ({ id, content, ...(meta ? { meta } : {}) })
const answer = (key: string, queue?: unknown[]) => ({
  ok: true, key, mode: 'orchestrator', has_more: false, total: 2, next_before: 0,
  messages: [row('user', 'hi', '2026-12-06T00:00:00Z'), row('assistant', 'hello', '2026-12-06T00:00:01Z')],
  ...(queue ? { queue } : {}),
})
const shown = () => store.getState().chat.messages.map(m => `${m.role}:${m.content}`)

beforeEach(() => {
  mocks.resumeChatSlot.mockReset()
  store.dispatch(sseSlots([slot(OTHER), slot(OPEN)]))
  store.dispatch(setActiveSlot(OTHER))
  store.dispatch(clearSlotState())
})
afterEach(() => {
  store.dispatch(setActiveSlot(null))
  store.dispatch(clearSlotState())
  store.dispatch(sseSlots([]))
})

describe('resumeFromHistory draws the queued cards the answer lists', () => {
  it('shows a revived chat its restored cards, held for the person', async () => {
    mocks.resumeChatSlot.mockResolvedValueOnce(answer(REVIVED, [card('qa1', 'send me later', { restored: true, held: true })]))
    await store.dispatch(resumeFromHistory({ key: REVIVED, title: REVIVED }))

    expect(store.getState().chat.activeSlot).toBe(REVIVED)
    expect(shown()).toEqual(['user:hi', 'assistant:hello', 'queued:send me later'])
    const queued = store.getState().chat.messages.find(m => m.role === 'queued')
    expect(queued?.meta).toMatchObject({ queueId: 'qa1', restored: true, held: true })
  })

  it('keeps the queued cards of a chat that is resumed while it is already on screen', async () => {
    store.dispatch(setActiveSlot(OPEN))
    store.dispatch(appendMessage({ role: 'user', content: 'hi', cls: 'msg msg-u', ts: '2026-12-06T00:00:00Z' }))
    store.dispatch(appendQueuedMessage({ slot: OPEN, content: 'later', ts: '2026-12-06T00:00:05Z', queueId: 'q9' }))
    expect(shown()).toEqual(['user:hi', 'queued:later'])

    mocks.resumeChatSlot.mockResolvedValueOnce(answer(OPEN, [card('q9', 'later')]))
    await store.dispatch(resumeFromHistory({ key: OPEN, title: OPEN }))

    expect(shown()).toEqual(['user:hi', 'assistant:hello', 'queued:later'])
  })

  it('draws several cards in the order the gateway lists them', async () => {
    mocks.resumeChatSlot.mockResolvedValueOnce(answer(OPEN, [card('q1', 'first'), card('q2', 'second', { held: true })]))
    await store.dispatch(resumeFromHistory({ key: OPEN, title: OPEN }))

    expect(shown()).toEqual(['user:hi', 'assistant:hello', 'queued:first', 'queued:second'])
  })

  it('draws no card when the answer lists none', async () => {
    mocks.resumeChatSlot.mockResolvedValueOnce(answer(REVIVED, []))
    await store.dispatch(resumeFromHistory({ key: REVIVED, title: REVIVED }))
    expect(shown()).toEqual(['user:hi', 'assistant:hello'])
  })

  it('opens a chat from an answer without a queue field as before', async () => {
    mocks.resumeChatSlot.mockResolvedValueOnce(answer(REVIVED))
    await store.dispatch(resumeFromHistory({ key: REVIVED, title: REVIVED }))
    expect(shown()).toEqual(['user:hi', 'assistant:hello'])
  })

  it('leaves the chat on screen alone when the person moved on before the answer landed', async () => {
    store.dispatch(appendMessage({ role: 'user', content: 'mine', cls: 'msg msg-u', ts: '2026-12-06T00:00:09Z' }))
    let land: (v: unknown) => void = () => {}
    mocks.resumeChatSlot.mockImplementationOnce(() => new Promise(r => { land = r }))
    const resumed = store.dispatch(resumeFromHistory({ key: REVIVED, title: REVIVED }))
    store.dispatch(setActiveSlot(OPEN))
    store.dispatch(clearSlotState())
    store.dispatch(appendMessage({ role: 'user', content: 'elsewhere', cls: 'msg msg-u', ts: '2026-12-06T00:00:10Z' }))
    land(answer(REVIVED, [card('qa1', 'send me later', { restored: true, held: true })]))
    await resumed

    expect(store.getState().chat.activeSlot).toBe(OPEN)
    expect(shown()).toEqual(['user:elsewhere'])
  })
})
