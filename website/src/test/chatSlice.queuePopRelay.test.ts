/**
 * A peer's queued `session_send` keeps its sender (`meta.relay`) through the
 * `queue_pop` rebuild.
 *
 * No `chat_message` echo follows for a user row, so `removeQueuedMessage`'s
 * rebuild IS the row in every open tab until the next reload. Without the
 * gateway-set sender on it, the drained peer message draws as a raw
 * `[sent by session …]` user bubble instead of the incoming session-message
 * card a reload shows.
 */
import { describe, it, expect } from 'vitest'
import reducer, { removeQueuedMessage } from '../store/chatSlice'

const initial = reducer(undefined, { type: '@@INIT' })
const WIRE = '[sent by session chat-1 via session_send]\n\nhello from chat-1'

function withQueued(slot: string) {
  return {
    ...initial,
    activeSlot: slot,
    messages: [{ role: 'queued', content: WIRE, cls: 'msg msg-queued', ts: 't1', meta: { queueId: 'q-1' } }],
  }
}

describe('removeQueuedMessage — a peer send keeps its sender through the queue_pop rebuild', () => {
  it('puts the frame relay on the rebuilt user row', () => {
    const state = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { relay: { senderKey: 'chat-1', via: 'session_send' } } }))
    const row = state.messages.find(m => m.role === 'user')
    expect(row?.meta).toEqual({ relay: { senderKey: 'chat-1', via: 'session_send' } })
  })

  it('drops a relay that is not a sender record', () => {
    const state = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { relay: { senderKey: '' } } }))
    const row = state.messages.find(m => m.role === 'user')
    expect(row?.meta?.relay).toBeUndefined()
  })

  it('keeps only the sender fields, never extra keys the frame carried', () => {
    const state = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { relay: { senderKey: 'chat-1', via: 'session_broadcast', extra: 'x' } } }))
    const row = state.messages.find(m => m.role === 'user')
    expect(row?.meta?.relay).toEqual({ senderKey: 'chat-1', via: 'session_broadcast' })
  })

  it("puts the gateway's workflow marker mark on the rebuilt user row, and only as the gateway writes it", () => {
    // Given a queued card, When its pop frame carries the mark
    const popped = (mark: unknown) => reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { kas_marker: mark } }))
      .messages.find(m => m.role === 'user')
    // Then the live row says what the stored row says
    expect(popped(true)?.meta).toEqual({ kas_marker: true })
    expect(popped('yes')?.meta?.kas_marker).toBeUndefined()
  })
})

describe('removeQueuedMessage — a card answer keeps its card, so no Edit, recall or pin takes it for typed words', () => {
  const pop = (held: object, frame: object) => {
    const from = withQueued('chat-2')
    from.messages[0].meta = { queueId: 'q-1', ...held }
    const state = reducer(from, removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: frame }))
    return state.messages.find(m => m.role === 'user')?.meta?.decisionCardId
  }

  it('with the card as it was answered, so the row is drawn as that card at once', () => {
    const face = { title: 'Ship it?' }
    const state = reducer(withQueued('chat-2'), removeQueuedMessage({ slot: 'chat-2', content: WIRE, queue_id: 'q-1', meta: { decisionCardId: 'card-1', decisionCardFace: face } }))
    expect(state.messages.find(m => m.role === 'user')?.meta?.decisionCardFace).toEqual(face)
  })

  it.each([
    ['the queue card', { decisionCardId: 'card-1' }, {}],
    ['the frame', {}, { decisionCardId: 'card-1' }],
  ])('from %s', (_from, held, frame) => {
    expect(pop(held, frame)).toBe('card-1')
  })

  it('puts none on a typed message, nor one that is no id', () => {
    expect(pop({}, {})).toBeUndefined()
    expect(pop({}, { decisionCardId: 7 })).toBeUndefined()
  })
})
