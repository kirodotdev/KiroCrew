/**
 * The row check an open page runs after a send ends `response-late` (#53865): two reads of the
 * chat's rows, 3 s and 13 s after the deadline. A found row confirms the send, a send found only in
 * the queue is left to a slot refresh, and two empty reads of an idle chat end only the local turn
 * and keep the bubble and the strip. Against the real store, with the read mocked and the clock fake.
 */
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest'
import { api } from '../api/client'
import type { ChatMessage } from '../types'
import { store, type AppDispatch } from '../store'
import { appendSlotMessage, endLocalTurn, selectPendingTurn, selectSlotMessages, selectSlotRunEpoch, sseChatMessage, startLocalTurn } from '../store/chatSlice'
import { checkUnrecordedSendSoon, UNRECORDED_SEND_READ_TIMEOUT_MS, UNRECORDED_SEND_READS_MS } from './useDeliveryWarningStrip'
import { deliveryWarningsFor, dismissDeliveryWarnings, removedSendsFor, warnDeliveryUnconfirmed } from '../utils/deliveryWarning'

const [FIRST, SECOND] = UNRECORDED_SEND_READS_MS
const rows = (slot: string, sendId: string) =>
  selectSlotMessages(store.getState(), slot).filter(m => m.role === 'user' && m.meta?.sendId === sendId)
const notices = (slot: string) => selectSlotMessages(store.getState(), slot).filter(m => m.role === 'notice')
const record = (slot: string, sendId: string) => deliveryWarningsFor(slot).find(r => r.sendId === sendId)
const page = (messages: ChatMessage[], running = false, queue: unknown[] = []) => ({ key: 'k', running, total: messages.length, has_more: false, next_before: 0, messages, queue })
const queueEntry = (sendId: string) => ({ id: 'q-' + sendId, content: 'did this land?', meta: { sendId } })
const userRow = (sendId: string): ChatMessage => ({ role: 'user', content: 'did this land?', cls: 'msg msg-u', meta: { sendId, mid: 'm-' + sendId } })
const earlier: ChatMessage = { role: 'assistant', content: 'earlier reply', cls: 'msg msg-a' }

/** The state the composer leaves after `response-late`: a pending bubble, its local turn and the
 *  warning. `thunks` counts the thunks the check dispatched: its only one is the slot refresh. */
function lateSend(slot: string, sendId: string, sent = 'did this land?', live: () => boolean = () => true) {
  store.dispatch(appendSlotMessage({ slot, message: { role: 'user', content: sent, cls: 'msg msg-u', meta: { optimistic: true, deliveryUnconfirmed: true, sendId } } }))
  store.dispatch(startLocalTurn(slot))
  warnDeliveryUnconfirmed(slot, { sendId, surface: 'page', epoch: selectSlotRunEpoch(store.getState(), slot), sent })
  const seen = { thunks: 0, done: 0 }
  const dispatch = ((action: unknown) => {
    if (typeof action === 'function') seen.thunks += 1
    return store.dispatch(action as never)
  }) as AppDispatch
  const cancel = checkUnrecordedSendSoon({ getState: store.getState, dispatch }, slot, 'page', sendId, live, () => { seen.done += 1 })
  return { seen, cancel }
}

const advance = async (ms: number) => { await vi.advanceTimersByTimeAsync(ms) }
const runBothReads = () => advance(SECOND)

/** Still today's warning state: the bubble pending, its turn, the strip, no new copy, no notice. */
function unchanged(slot: string, sendId: string) {
  expect(rows(slot, sendId).map(m => !!m.meta?.deliveryUnconfirmed)).toEqual([true])
  expect(selectPendingTurn(store.getState(), slot)).toBe(true)
  expect(deliveryWarningsFor(slot).map(r => [r.sendId, !!r.unrecorded])).toEqual([[sendId, false]])
  expect(notices(slot)).toHaveLength(0)
}

describe('the row check after a send ends response-late', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers() })

  it('ends only the local turn when both reads find no row and the chat is not running', async () => {
    const slot = 'late-slot-absent'
    const read = vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([earlier]) as never)
    const { seen } = lateSend(slot, 's1', 'lost text')
    await advance(FIRST - 1)
    expect(read, 'not before the first read is due').not.toHaveBeenCalled()
    await advance(1)
    expect(read).toHaveBeenCalledTimes(1)
    unchanged(slot, 's1')
    await advance(SECOND - FIRST)
    expect(read).toHaveBeenCalledTimes(2)
    expect(selectPendingTurn(store.getState(), slot), 'Stop goes').toBe(false)
    expect(rows(slot, 's1').map(m => [m.content, !!m.meta?.optimistic, !!m.meta?.deliveryUnconfirmed]), 'the bubble stays pending').toEqual([['lost text', true, true]])
    expect(record(slot, 's1')?.unrecorded, 'the strip stays and says the chat has no record yet').toBe(true)
    expect(removedSendsFor(slot), 'nothing is removed or handed back').toEqual([])
    expect(notices(slot)).toHaveLength(0)
    expect(seen).toEqual({ thunks: 0, done: 1 })
  })

  it('keeps the strip after two empty reads, so Remove still hands the text back', async () => {
    const slot = 'late-slot-absent-remove'
    vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([earlier]) as never)
    lateSend(slot, 's1b', 'lost text')
    await runBothReads()
    const restored: string[] = []
    dismissDeliveryWarnings<string>(slot, 'page', { stillPending: () => true, dropRow: () => {}, restore: sent => { restored.push(sent); return true }, merge: a => a })
    expect(restored).toEqual(['lost text'])
    expect(removedSendsFor(slot)).toEqual(['s1b'])
  })

  it('confirms the send when the second read finds the row, and keeps a running turn', async () => {
    const slot = 'late-slot-second'
    const read = vi.spyOn(api, 'chatSlotPage')
      .mockResolvedValueOnce(page([earlier]) as never)
      .mockResolvedValueOnce(page([earlier, userRow('s2')], true) as never)
    const { seen } = lateSend(slot, 's2')
    await runBothReads()
    expect(read).toHaveBeenCalledTimes(2)
    expect(rows(slot, 's2').map(m => [!!m.meta?.optimistic, !!m.meta?.deliveryUnconfirmed])).toEqual([[false, false]])
    expect(deliveryWarningsFor(slot), 'the strip goes').toEqual([])
    expect(notices(slot)).toHaveLength(0)
    expect(selectPendingTurn(store.getState(), slot), 'a running chat keeps its turn').toBe(true)
    expect(seen.thunks, 'no refresh while the chat runs').toBe(0)
  })

  it('confirms on the first read, ends the turn and refreshes the slot once when the chat is not running', async () => {
    const slot = 'late-slot-present'
    const read = vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([userRow('s3')]) as never)
    const { seen } = lateSend(slot, 's3')
    await runBothReads()
    expect(read, 'a found row ends the check').toHaveBeenCalledTimes(1)
    expect(rows(slot, 's3').map(m => !!m.meta?.optimistic)).toEqual([false])
    expect(selectPendingTurn(store.getState(), slot), 'Stop goes').toBe(false)
    expect(notices(slot)).toHaveLength(0)
    expect(seen, 'one slot refresh, so the reply shows').toEqual({ thunks: 1, done: 1 })
  })

  it('does not confirm a send found only in the queue, and refreshes the slot once instead', async () => {
    const slot = 'late-slot-queued'
    const read = vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([earlier], true, [queueEntry('s3q')]) as never)
    const { seen } = lateSend(slot, 's3q')
    await runBothReads()
    expect(read, 'a queued match ends the check').toHaveBeenCalledTimes(1)
    expect(rows(slot, 's3q').map(m => [!!m.meta?.optimistic, !!m.meta?.deliveryUnconfirmed]), 'the bubble is not confirmed').toEqual([[true, true]])
    expect(selectPendingTurn(store.getState(), slot), 'the queued send keeps the turn').toBe(true)
    expect(record(slot, 's3q')?.unrecorded).toBeUndefined()
    expect(notices(slot)).toHaveLength(0)
    expect(seen, 'one slot refresh hydrates the queue card').toEqual({ thunks: 1, done: 1 })
  })

  it('confirms a send found as a stored user row, even while the queue holds another send', async () => {
    const slot = 'late-slot-row-and-queue'
    vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([userRow('s3r')], true, [queueEntry('other')]) as never)
    const { seen } = lateSend(slot, 's3r')
    await runBothReads()
    expect(rows(slot, 's3r').map(m => [!!m.meta?.optimistic, !!m.meta?.deliveryUnconfirmed])).toEqual([[false, false]])
    expect(deliveryWarningsFor(slot), 'the strip goes').toEqual([])
    expect(seen, 'no refresh while the chat runs').toEqual({ thunks: 0, done: 1 })
  })

  it('leaves everything as it was when the chat is running', async () => {
    const slot = 'late-slot-running'
    vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([earlier], true) as never)
    const { seen } = lateSend(slot, 's4')
    await runBothReads()
    unchanged(slot, 's4')
    expect(seen).toEqual({ thunks: 0, done: 1 })
  })

  it('leaves everything as it was when a read fails', async () => {
    const slot = 'late-slot-offline'
    vi.spyOn(api, 'chatSlotPage')
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(page([earlier]) as never)
    lateSend(slot, 's5')
    await runBothReads()
    unchanged(slot, 's5')
  })

  it('confirms on the second read even when the first one failed', async () => {
    const slot = 'late-slot-offline-then-row'
    vi.spyOn(api, 'chatSlotPage')
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(page([userRow('s5b')], true) as never)
    lateSend(slot, 's5b')
    await runBothReads()
    expect(rows(slot, 's5b').map(m => !!m.meta?.optimistic)).toEqual([false])
  })

  it('aborts a read that never answers and leaves everything as it was', async () => {
    const slot = 'late-slot-hung'
    const signals: (AbortSignal | undefined)[] = []
    vi.spyOn(api, 'chatSlotPage').mockImplementation(((_s: string, _l: number, _b?: number, signal?: AbortSignal) => {
      signals.push(signal)
      return new Promise(() => {})
    }) as never)
    lateSend(slot, 's6')
    await advance(FIRST + UNRECORDED_SEND_READ_TIMEOUT_MS)
    expect(signals).toHaveLength(1)
    expect(signals[0]?.aborted).toBe(true)
    await advance(SECOND + UNRECORDED_SEND_READ_TIMEOUT_MS)
    expect(signals.every(s => s?.aborted)).toBe(true)
    unchanged(slot, 's6')
  })

  it('does not read at all once a late echo confirmed the send first', async () => {
    const slot = 'late-slot-echo'
    const read = vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([]) as never)
    const { seen } = lateSend(slot, 's9')
    store.dispatch(sseChatMessage({ slot, role: 'user', content: 'did this land?', meta: { sendId: 's9', mid: 'm9' } }))
    await runBothReads()
    expect(read).not.toHaveBeenCalled()
    expect(rows(slot, 's9').map(m => !!m.meta?.optimistic)).toEqual([false])
    expect(seen.done, 'a check that stood down ends').toBe(1)
  })

  it('changes nothing when the echo lands while the second read is out', async () => {
    const slot = 'late-slot-race'
    let answer: (v: unknown) => void = () => {}
    vi.spyOn(api, 'chatSlotPage')
      .mockResolvedValueOnce(page([]) as never)
      .mockImplementationOnce(() => new Promise(r => { answer = r }) as never)
    lateSend(slot, 's10')
    await runBothReads()
    store.dispatch(sseChatMessage({ slot, role: 'user', content: 'did this land?', meta: { sendId: 's10', mid: 'm10' } }))
    answer(page([]))
    await advance(0)
    expect(rows(slot, 's10').map(m => !!m.meta?.optimistic)).toEqual([false])
    expect(selectPendingTurn(store.getState(), slot)).toBe(true)
    expect(notices(slot)).toHaveLength(0)
  })

  it('does not read once the person removed the message first', async () => {
    const slot = 'late-slot-removed'
    const read = vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([]) as never)
    lateSend(slot, 's11')
    dismissDeliveryWarnings<string>(slot, 'page', { stillPending: () => true, dropRow: () => {}, restore: () => true, merge: a => a })
    await runBothReads()
    expect(read).not.toHaveBeenCalled()
    expect(notices(slot)).toHaveLength(0)
  })

  it('stands down when Stop ends the turn before the check', async () => {
    const slot = 'late-slot-stop'
    const read = vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([]) as never)
    lateSend(slot, 's12')
    store.dispatch(endLocalTurn(slot))
    await runBothReads()
    expect(read).not.toHaveBeenCalled()
    expect(rows(slot, 's12')).toHaveLength(1)
    expect(record(slot, 's12')?.unrecorded).toBeUndefined()
  })

  it('stands down when the composer leaves the slot or unmounts', async () => {
    const slot = 'late-slot-left'
    let onSlot = true
    const read = vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([]) as never)
    const { seen } = lateSend(slot, 's13', 'kept text', () => onSlot)
    onSlot = false
    await runBothReads()
    expect(read).not.toHaveBeenCalled()
    expect(rows(slot, 's13'), 'the text stays in its bubble and record').toHaveLength(1)
    expect(deliveryWarningsFor(slot).map(r => r.sendId)).toEqual(['s13'])
    expect(selectPendingTurn(store.getState(), slot)).toBe(true)
    expect(seen.done).toBe(1)
  })

  it('stands down once cancelled, also between the two reads', async () => {
    const slot = 'late-slot-cancel'
    const read = vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([]) as never)
    const { seen, cancel } = lateSend(slot, 's14')
    await advance(FIRST)
    expect(read).toHaveBeenCalledTimes(1)
    cancel()
    cancel()
    await runBothReads()
    expect(read).toHaveBeenCalledTimes(1)
    unchanged(slot, 's14')
    expect(seen.done, 'done runs once').toBe(1)
  })

  it('leaves a turn that started after the send alone', async () => {
    const slot = 'late-slot-newturn'
    vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([]) as never)
    lateSend(slot, 's15')
    store.dispatch(startLocalTurn(slot))
    await runBothReads()
    expect(rows(slot, 's15')).toHaveLength(1)
    expect(selectPendingTurn(store.getState(), slot)).toBe(true)
    expect(record(slot, 's15')?.unrecorded).toBeUndefined()
  })

  it('with two late sends, the newer turn makes the older check stand down and its own check decide', async () => {
    const slot = 'late-slot-two'
    vi.spyOn(api, 'chatSlotPage').mockResolvedValue(page([earlier]) as never)
    lateSend(slot, 's16', 'older text')
    await advance(1_000)
    lateSend(slot, 's17', 'newer text')
    await advance(SECOND + 1_000)
    expect(record(slot, 's16')?.unrecorded, 'the older send keeps today\'s copy').toBeUndefined()
    expect(record(slot, 's17')?.unrecorded).toBe(true)
    expect(rows(slot, 's16')).toHaveLength(1)
    expect(rows(slot, 's17')).toHaveLength(1)
    expect(selectPendingTurn(store.getState(), slot)).toBe(false)
  })
})
