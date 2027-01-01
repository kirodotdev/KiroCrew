import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import { SESSION_LOADING_WAIT_MS } from '../api/sessionLoading'
import { SEND_ABORT_MS, abortPendingSends, holdForStop, sendTurn } from '../chat-core/transport/sendTurn'

// A send into a chat the gateway still has to rebuild after a start is refused with
// `session_loading`, and nothing of it was delivered. The composer's bubble stays
// pending while the same send is made again. Time moves only by fake timers.

const answer = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })
const loading = () => answer(409, { error: 'Session is still loading', code: 'session_loading' })

/** The gateway: refuses the sends listed in *refusals*, then takes the next one. */
function gateway(refusals: Array<() => Response>) {
  const asked: unknown[] = []
  const taken: unknown[] = []
  const sendChat = vi.spyOn(api, 'sendChat').mockImplementation((async (message: string, slot?: string, _t?: string, _s?: AbortSignal, meta?: Record<string, unknown>) => {
    asked.push({ message, slot, sendId: meta?.sendId })
    const refusal = refusals.length > 1 ? refusals.shift() : refusals[0]
    if (refusal) return refusal()
    taken.push(meta?.sendId)
    return answer(200, { ok: true, mid: 'm-1' })
  }) as never)
  return { asked, taken, sendChat, open: () => { refusals.length = 0 } }
}

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

describe('a send into a chat that is still loading', () => {
  it('is made again with the same sendId, and arrives once', async () => {
    const crew = gateway([loading, loading, () => { crew.taken.push('s-1'); return answer(200, { ok: true, mid: 'm-1' }) }])
    let settled = false
    const sent = sendTurn({ message: 'hi', slot: 'chat-1', meta: { sendId: 's-1' } }).finally(() => { settled = true })
    await vi.advanceTimersByTimeAsync(0)
    expect(crew.asked).toHaveLength(1)
    // The caller hears nothing yet, so its bubble stays pending.
    expect(settled).toBe(false)

    await vi.runAllTimersAsync()
    await expect(sent).resolves.toMatchObject({ status: 'dispatched', body: { mid: 'm-1' } })
    expect(crew.asked).toEqual(Array.from({ length: 3 }, () => ({ message: 'hi', slot: 'chat-1', sendId: 's-1' })))
    expect(crew.taken).toEqual(['s-1'])
  })

  it('hands the text back with the gateway\'s reason once the wait is used up', async () => {
    const crew = gateway([loading])
    const sent = sendTurn({ message: 'hi', slot: 'chat-1' })
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS + 5_000)
    await expect(sent).resolves.toMatchObject({ status: 'refused', reason: 'Session is still loading' })
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS)
    expect(crew.taken).toEqual([])
    expect(crew.asked.length).toBeLessThan(25)
  })

  it('a Stop between two tries ends it, as a send that never left', async () => {
    const crew = gateway([loading])
    const sent = sendTurn({ message: 'hi', slot: 'chat-1', stopHold: holdForStop('chat-1') })
    await vi.advanceTimersByTimeAsync(0)
    expect(crew.asked).toHaveLength(1)
    expect(abortPendingSends('chat-1')).toBe(true)
    await expect(sent).resolves.toMatchObject({ status: 'response-late', unsent: true })
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS)
    expect(crew.asked).toHaveLength(1)
  })

  it('one no longer wanted between two tries leaves no more, as a send that never left', async () => {
    const crew = gateway([loading])
    let wanted = true
    const out: boolean[] = []
    const sent = sendTurn({ message: 'hi', slot: 'chat-1', wanted: () => wanted, onOut: o => out.push(o) })
    await vi.advanceTimersByTimeAsync(0)
    expect(crew.asked).toHaveLength(1)
    expect(out).toEqual([true, false])
    wanted = false
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS)
    await expect(sent).resolves.toMatchObject({ status: 'response-late', unsent: true })
    expect(crew.asked).toHaveLength(1)
  })

  it('gives each try its own deadline', async () => {
    // The gateway holds the second one until just before it, then takes the third.
    const held = () => new Promise(resolve => setTimeout(() => resolve(loading()), SEND_ABORT_MS - 100))
    const replies = [() => held(), () => held(), async () => answer(200, { ok: true })]
    vi.spyOn(api, 'sendChat').mockImplementation(((_m: string, _s?: string, _t?: string, signal?: AbortSignal) => new Promise((resolve, reject) => {
      signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')), { once: true })
      void (replies.shift()!() as Promise<Response>).then(resolve)
    })) as never)
    const sent = sendTurn({ message: 'hi', slot: 'chat-1' })
    await vi.runAllTimersAsync()
    await expect(sent).resolves.toMatchObject({ status: 'dispatched' })
  })

  it('one the gateway dropped for another client\'s Stop is not made again', async () => {
    const reason = 'The session was stopped before this could start'
    const crew = gateway([loading, () => answer(409, { error: reason, code: 'stopped_before_start' })])
    const sent = sendTurn({ message: 'hi', slot: 'chat-1' })
    await vi.runAllTimersAsync()
    await expect(sent).resolves.toMatchObject({ status: 'refused', reason })
    expect(crew.asked).toHaveLength(2)
    expect(crew.taken).toEqual([])
  })

  it('any other refusal is final at once', async () => {
    const crew = gateway([() => answer(409, { error: 'someone sent first', code: 'send_race' })])
    await expect(sendTurn({ message: 'hi', slot: 'chat-1' })).resolves.toMatchObject({ status: 'refused', reason: 'someone sent first' })
    expect(crew.asked).toHaveLength(1)
    expect(vi.getTimerCount()).toBe(0)
  })
})
