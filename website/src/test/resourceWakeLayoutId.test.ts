/**
 * `resourceWakeLayoutId`: a steered resource wake the turn did not take keeps ONE
 * Framer Motion `layoutId` across its steer row and the `inject` row it drains as
 * (website/AGENTS.md: a persistent element that changes form or place stays one
 * element). While it drains, the row stays drawn and its queue card is not drawn,
 * so the row itself becomes the `inject` row. A loop's steer, a person's row, a
 * queue card and a later wake of the same subscription keep their own.
 */
import { describe, it, expect } from 'vitest'
import type { ChatMessage } from '../types'
import reducer, { appendQueuedMessage, appendSlotMessage, setActiveSlot, sseChatMessagePatchByTs } from '../store/chatSlice'
import { isHiddenSupersededSteer, resourceWakeLayoutId, resourceSteerRowMid } from '../pages/chat/groupDisplayItems'
import { splitPaneMessages } from '../components/QueueStack'
import './mockApiClient'

const WAKE = '[Webhook wake]\nSubscription "fake" (sub-1): 1 event, 1 subject.'
const steerRow = (mid: string, steerState: string, loopId = 'resource:sub-1'): ChatMessage =>
  ({ role: 'nudge', content: WAKE, cls: 'msg msg-nudge', meta: { steer: true, steerState, mid, nudge: { cycle: 0, loop_id: loopId } } } as unknown as ChatMessage)
const injectRow = (mid: string): ChatMessage =>
  ({ role: 'inject', content: WAKE, cls: 'msg msg-inject', meta: { injectKind: 'resource', resourceSubscription: 'sub-1', mid } } as unknown as ChatMessage)
const reply = (content: string): ChatMessage => ({ role: 'assistant', content } as ChatMessage)
const REQUEUED = { kind: 'resource_wake', requeuedSteer: true }

/** The slot's rows after a live `requeued` patch on steer row `m-1`, then the
 *  given queue pushes. */
function liveRequeue(before: ChatMessage[], pushes: Array<{ content: string; meta: Record<string, unknown> }>): ChatMessage[] {
  let state = reducer(reducer(undefined, { type: '@@INIT' }), setActiveSlot('chat-1'))
  for (const message of [...before, steerRow('m-1', 'written')]) state = reducer(state, appendSlotMessage({ slot: 'chat-1', message }))
  state = reducer(state, sseChatMessagePatchByTs({ slot: 'chat-1', ts: '', mid: 'm-1', meta: { steerState: 'requeued' } }))
  pushes.forEach((p, i) => {
    state = reducer(state, appendQueuedMessage({ slot: 'chat-1', content: p.content, ts: `t-q${i}`, queue_id: `q-${i}`, meta: p.meta }))
  })
  return state.messages
}
const rowAt = (msgs: ChatMessage[]) => msgs.findIndex(m => m.role === 'nudge')

describe('resourceWakeLayoutId', () => {
  it('gives the steer row and its inject row one layoutId, and the queue card none', () => {
    const rows = liveRequeue([reply('held')], [{ content: WAKE, meta: REQUEUED }])
    const card = rows.find(m => m.role === 'queued')!
    const steer = rows.find(m => m.role === 'nudge')!
    const transcript = [...rows.filter(m => m.role !== 'queued'), injectRow('m-2'), reply('pong')]

    expect(resourceWakeLayoutId(steer)).toBe('resource-wake-m-1')
    expect(resourceWakeLayoutId(card)).toBeUndefined()
    expect(resourceWakeLayoutId(transcript[2], transcript, 2)).toBe('resource-wake-m-1')
  })

  it('keeps a live requeued steer row drawn and its draining card undrawn', () => {
    const rows = liveRequeue([], [{ content: WAKE, meta: REQUEUED }])

    expect(isHiddenSupersededSteer(rows, rowAt(rows))).toBe(false)
    expect(rows.find(m => m.role === 'queued')!.meta?.heldByRow).toBe(true)
    expect(splitPaneMessages(rows).queuedMessages).toEqual([])
    // A reload's row carries no client mark: a requeued resource steer is hidden there.
    expect(isHiddenSupersededSteer([steerRow('m-1', 'requeued')], 0)).toBe(true)
  })

  it('hides the live steer row in the same list its inject row arrives in', () => {
    const rows = [...liveRequeue([], [{ content: WAKE, meta: REQUEUED }]).filter(m => m.role !== 'queued'), injectRow('m-2')]
    const injectAt = rows.findIndex(m => m.role === 'inject')

    expect(isHiddenSupersededSteer(rows, rowAt(rows))).toBe(true)
    expect(resourceWakeLayoutId(rows[injectAt], rows, injectAt)).toBe('resource-wake-m-1')
  })

  it('draws the card when another queued message waits ahead of it', () => {
    const rows = liveRequeue([], [{ content: 'a person queued this first', meta: {} }, { content: WAKE, meta: REQUEUED }])
    const card = rows.find(m => m.role === 'queued' && m.content === WAKE)!

    expect(card.meta?.heldByRow).toBeUndefined()
    expect(splitPaneMessages(rows).queuedMessages.map(m => m.content)).toContain(WAKE)
  })

  it('holds no card that is not a requeued resource steer', () => {
    const plain = liveRequeue([], [{ content: WAKE, meta: { kind: 'resource_wake' } }])

    expect(plain.find(m => m.role === 'queued')!.meta?.heldByRow).toBeUndefined()
    expect(splitPaneMessages(plain).queuedMessages).toHaveLength(1)
  })

  it("keeps a loop's steer row and a person's row out of it", () => {
    const user = { role: 'user', content: WAKE, meta: { steer: true, steerState: 'requeued', mid: 'u-1' } } as unknown as ChatMessage

    expect(resourceWakeLayoutId(steerRow('m-1', 'requeued', 'loop-7'))).toBeUndefined()
    expect(resourceWakeLayoutId(user)).toBeUndefined()
  })

  it('gives a later wake of the same subscription its own layoutId', () => {
    const rows = [steerRow('m-1', 'superseded'), injectRow('m-2'), reply('pong'), steerRow('m-3', 'requeued'), injectRow('m-4')]

    expect(resourceWakeLayoutId(rows[1], rows, 1)).toBe('resource-wake-m-1')
    expect(resourceWakeLayoutId(rows[3])).toBe('resource-wake-m-3')
    expect(resourceWakeLayoutId(rows[4], rows, 4)).toBe('resource-wake-m-3')
  })

  it('ties no inject row to a steer the turn took or one an earlier inject drained', () => {
    const taken = [steerRow('m-1', 'consumed'), injectRow('m-2')]
    const drained = [steerRow('m-1', 'superseded'), injectRow('m-2'), injectRow('m-3')]

    expect(resourceWakeLayoutId(taken[1], taken, 1)).toBeUndefined()
    expect(resourceSteerRowMid(drained, 2, WAKE)).toBeUndefined()
    expect(resourceWakeLayoutId(drained[2], drained, 2)).toBeUndefined()
  })
})
