/**
 * The owner's answer on a note outlives a notifications fetch that began
 * before it, as a newer local ack does (`setNotificationFeedback`).
 */
import { describe, it, expect } from 'vitest'
import reducer, { fetchNotifications, setNotificationFeedback } from './notificationsSlice'
import type { Notification } from '../types'

const note = (ts: string, extra: Partial<Notification> = {}): Notification =>
  ({ ts, title: `note ${ts}`, body: 'body', acked: false, learn_bot: 'release-helper', channel: 'system.agent', ...extra }) as Notification

/** A fresh copy each call, as a parsed HTTP reply would be. `ackSeq` is the
 *  counter the fetch read when it began. */
const reply = (items: Notification[], ackSeq: number) => ({
  type: fetchNotifications.fulfilled.type,
  payload: { items: JSON.parse(JSON.stringify(items)) as Notification[], seq: 0, ackSeq },
})

describe('an answer and the fetch merge', () => {
  it('keeps an answer that a fetch begun before it does not list', () => {
    let state = reducer(undefined, reply([note('t1')], 0))
    const began = state.ackSeq ?? 0
    state = reducer(state, setNotificationFeedback({ ts: 't1', feedback: 'later' }))
    state = reducer(state, reply([note('t1')], began))
    expect(state.items[0].feedback).toBe('later')
  })

  it('takes the answer a fetch begun after it lists', () => {
    let state = reducer(undefined, reply([note('t1')], 0))
    state = reducer(state, setNotificationFeedback({ ts: 't1', feedback: 'later' }))
    state = reducer(state, reply([note('t1', { feedback: 'sooner' })], state.ackSeq ?? 0))
    expect(state.items[0].feedback).toBe('sooner')
  })

  it('drops the answer stamp with its row', () => {
    let state = reducer(undefined, reply([note('t1'), note('t2')], 0))
    state = reducer(state, setNotificationFeedback({ ts: 't1', feedback: 'later' }))
    state = reducer(state, reply([note('t2')], state.ackSeq ?? 0))
    expect(state.feedbackSeqByTs).toEqual({})
  })

  it('changes nothing for an unknown row or a value that is not an answer', () => {
    const state = reducer(undefined, reply([note('t1')], 0))
    expect(reducer(state, setNotificationFeedback({ ts: 'gone', feedback: 'later' }))).toBe(state)
    expect(reducer(state, setNotificationFeedback({ ts: 't1', feedback: 'maybe' }))).toBe(state)
  })
})
