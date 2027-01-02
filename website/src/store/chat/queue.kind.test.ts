/**
 * A live `queue_push` card keeps the entry's `kind` and `appLabel`, as queue
 * hydration does, so a cron or app card is classed the same either way.
 */
import { describe, expect, it } from 'vitest'
import reducer, { appendQueuedMessage, hydrateSlotMessages } from '../chatSlice'
import { withQueuedAsBubbles } from '../../components/chat/crewmateBubbles'
import { answeredFaceOf } from '../../decisionCards/AnsweredCard'

const slot = 'kind-slot'
const ts = '2026-11-05T17:00:00Z'
const cold = () => reducer(undefined, { type: '@@INIT' })
const rows = (state: ReturnType<typeof cold>) => state.slotMessages[slot] ?? []

describe('queued card kind', () => {
  it('rides a pushed app card', () => {
    const state = reducer(cold(), appendQueuedMessage({ slot, content: 'from app', ts, queue_id: 'q1', meta: { kind: 'mcp_app_message', appLabel: 'demo/app' } }))
    expect(rows(state)[0].meta?.kind).toBe('mcp_app_message')
    expect(rows(state)[0].meta?.appLabel).toBe('demo/app')
  })

  it('rides a pushed decision card answer, so its card offers no edit', () => {
    const card = 'c'.repeat(32)
    const state = reducer(cold(), appendQueuedMessage({ slot, content: '[Decision card: Ship?] Ship it', ts, queue_id: 'q3', meta: { decisionCardId: card } }))
    expect(rows(state)[0].meta?.decisionCardId).toBe(card)
  })

  // A Bot's chat draws a waiting answer in place: as the card, never first as its words.
  const FACE = { title: 'Ship?', owner_name: 'Release-Bot', answers: [{ id: 'a', label: 'Ship it' }], chosen: 'a' }
  const answer = { decisionCardId: 'c'.repeat(32), decisionCardFace: FACE }
  it.each([
    ['a pushed answer', appendQueuedMessage({ slot, content: '[Decision card: Ship?] Ship it', ts, queue_id: 'q4', meta: answer })],
    ['an answer read with the chat', hydrateSlotMessages({ slot, messages: [], queue: [{ id: 'q4', content: '[Decision card: Ship?] Ship it', meta: answer }], bounded: false } as unknown as Parameters<typeof hydrateSlotMessages>[0])],
  ])('draws %s as its card while it waits', (_from, action) => {
    const waiting = rows(reducer(cold(), action))
    const [bubble] = withQueuedAsBubbles(waiting, waiting)
    expect(bubble.role).toBe('user')
    expect(answeredFaceOf(bubble.meta)).toEqual(FACE)
  })

  it('ignores values that are not text', () => {
    const state = reducer(cold(), appendQueuedMessage({ slot, content: 'typed', ts, queue_id: 'q2', meta: { kind: 7, appLabel: '' } }))
    expect(rows(state)[0].meta?.kind).toBeUndefined()
    expect(rows(state)[0].meta?.appLabel).toBeUndefined()
  })
})
