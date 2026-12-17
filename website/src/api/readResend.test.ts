/**
 * A read sent before the socket dropped is sent again when it reconnects.
 *
 * A phone that loses signal leaves its reads hanging on connections that are gone,
 * and each holds a place in the read gate, so nothing after them goes out either:
 * a jump to an older message then waits on a page that never comes. The reconnect
 * gives such reads up and sends them again, and the caller gets the second answer.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from './client'
import { resendReadsAfterReconnect, sendResendable } from './readResend'
import { READ_GATE_WIDTH, __resetReadGateForTests } from './readGate'
import { __resetGatewayConnectedForTests, setGatewayConnected } from '../utils/errorReport'

interface Call { url: string; method: string; signal: AbortSignal | undefined; answer: (r: Response) => void; fail: (e: unknown) => void }
let calls: Call[] = []

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
const settle = () => vi.advanceTimersByTimeAsync(0)
const rejectCall = (i: number, e: unknown) => calls[i].fail(e)
const reads = (url?: string) => calls.filter(c => c.method === 'GET' && (!url || c.url.includes(url)))

beforeEach(() => {
  vi.useFakeTimers()
  calls = []
  __resetReadGateForTests()
  __resetGatewayConnectedForTests()
  resendReadsAfterReconnect() // forget reads another test left out
  calls = []
  // Like fetch(): a request whose signal aborts rejects with the signal's reason.
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => new Promise<Response>((answer, fail) => {
    const signal = init?.signal ?? undefined
    calls.push({ url: String(url), method: (init?.method ?? 'GET').toUpperCase(), signal, answer, fail })
    signal?.addEventListener('abort', () => fail(signal.reason), { once: true })
  })))
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('a read out when the socket reconnects', () => {
  it('is sent again, and its caller gets the new answer with no error', async () => {
    const read = api.crewWorkers('root-a')
    await settle()
    expect(reads()).toHaveLength(1)

    resendReadsAfterReconnect()
    await settle()
    expect(calls[0].signal?.aborted).toBe(true)
    expect(reads('root-a')).toHaveLength(2)

    calls[1].answer(json({ workers: [{ id: 'w1' }] }))
    await expect(read).resolves.toMatchObject({ workers: [{ id: 'w1' }] })
  })

  it('frees the gate: the reads that waited behind the hung ones go out once the resent ones answer', async () => {
    const hung = Array.from({ length: READ_GATE_WIDTH }, (_, i) => api.crewWorkers(`hung-${i}`))
    const waiting = api.crewWorkers('waiting')
    await settle()
    expect(reads('waiting')).toHaveLength(0)

    resendReadsAfterReconnect()
    await settle()
    expect(reads('hung-')).toHaveLength(READ_GATE_WIDTH * 2)
    for (const c of calls.slice(READ_GATE_WIDTH)) c.answer(json({ workers: [] }))
    await Promise.all(hung)
    await settle()
    expect(reads('waiting')).toHaveLength(1)
    reads('waiting')[0].answer(json({ workers: [] }))
    await expect(waiting).resolves.toEqual({ workers: [] })
  })

  it('is sent once more when a dead idle connection took the resend, and the last send waits', async () => {
    const read = api.crewWorkers('root-b')
    await settle()
    resendReadsAfterReconnect()
    await settle()
    expect(reads('root-b')).toHaveLength(2)
    await vi.advanceTimersByTimeAsync(2_999)
    expect(reads('root-b')).toHaveLength(2)
    await vi.advanceTimersByTimeAsync(1)
    expect(reads('root-b')).toHaveLength(3)
    await vi.advanceTimersByTimeAsync(3_000)
    expect(reads('root-b')).toHaveLength(4)
    // The third send after the reconnect has no timer: a slow answer is still awaited.
    await vi.advanceTimersByTimeAsync(60_000)
    expect(reads('root-b')).toHaveLength(4)
    calls[3].answer(json({ workers: [] }))
    await expect(read).resolves.toEqual({ workers: [] })
  })

  it('waits for the next reconnect when the link drops again before the resend reaches the gateway', async () => {
    const read = api.crewWorkers('root-d')
    let settled = false
    void read.then(() => { settled = true }, () => { settled = true })
    await settle()
    resendReadsAfterReconnect()
    await settle()
    // The second drop: the gateway is offline again and the resend cannot connect.
    setGatewayConnected(false)
    expect(calls[1].url).toContain('root-d')
    rejectCall(1, new TypeError('Failed to fetch'))
    await settle()
    expect(settled).toBe(false)
    expect(reads('root-d')).toHaveLength(2)
    resendReadsAfterReconnect()
    await settle()
    expect(reads('root-d')).toHaveLength(3)
    calls[2].answer(json({ workers: [] }))
    await expect(read).resolves.toEqual({ workers: [] })
  })

  it('a parked resend goes out when the gateway is marked connected, with no second reconnect', async () => {
    const read = api.crewWorkers('root-e')
    await settle()
    resendReadsAfterReconnect()
    await settle()
    setGatewayConnected(false)
    rejectCall(1, new TypeError('Failed to fetch'))
    await settle()
    expect(reads('root-e')).toHaveLength(2)
    setGatewayConnected(true)
    await settle()
    expect(reads('root-e')).toHaveLength(3)
    calls[2].answer(json({ workers: [] }))
    await expect(read).resolves.toEqual({ workers: [] })
  })

  it('while the gateway is up, a resend that cannot connect is sent again within the budget, then fails', async () => {
    const read = api.crewWorkers('root-f')
    const outcome = read.then(() => 'answered', (e: unknown) => e)
    await settle()
    resendReadsAfterReconnect()
    await settle()
    // A dead pooled connection resets at once; the socket stays healthy.
    rejectCall(1, new TypeError('Failed to fetch'))
    await settle()
    expect(reads('root-f')).toHaveLength(3)
    rejectCall(2, new TypeError('Failed to fetch'))
    await settle()
    expect(reads('root-f')).toHaveLength(4)
    rejectCall(3, new TypeError('Failed to fetch'))
    let result: unknown = 'pending'
    void outcome.then((v) => { result = v })
    await settle()
    expect(result).not.toBe('pending')
    expect(result).not.toBe('answered')
    expect(reads('root-f')).toHaveLength(4)
  })

  it('is sent again at each of two reconnects in a row', async () => {
    const read = api.crewWorkers('root-c')
    await settle()
    resendReadsAfterReconnect()
    await settle()
    resendReadsAfterReconnect()
    await settle()
    expect(reads('root-c')).toHaveLength(3)
    expect(calls[1].signal?.aborted).toBe(true)
    calls[2].answer(json({ workers: [] }))
    await expect(read).resolves.toEqual({ workers: [] })
  })
})

describe('reads the reconnect leaves alone', () => {
  it('a slow read with no reconnect is never given up', async () => {
    const read = api.crewWorkers('slow')
    await settle()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(reads('slow')).toHaveLength(1)
    expect(calls[0].signal?.aborted).toBe(false)
    calls[0].answer(json({ workers: [] }))
    await expect(read).resolves.toEqual({ workers: [] })
  })

  it('a read that already answered is not sent again', async () => {
    const read = api.crewWorkers('done')
    await settle()
    calls[0].answer(json({ workers: [] }))
    await read
    resendReadsAfterReconnect()
    await settle()
    expect(reads('done')).toHaveLength(1)
  })

  it("a read its caller aborted ends with the caller's abort and is not sent again", async () => {
    const controller = new AbortController()
    const read = api.chatSlotDetail('slot-x', 100, 500, controller.signal)
    await settle()
    expect(reads('slot-x')).toHaveLength(1)
    controller.abort(new DOMException('switched', 'AbortError'))
    resendReadsAfterReconnect()
    await expect(read).rejects.toMatchObject({ name: 'AbortError' })
    await settle()
    expect(reads('slot-x')).toHaveLength(1)
  })

  it("the caller's abort still reaches a read whose headers arrived and whose body stalls", async () => {
    const controller = new AbortController()
    const send = vi.fn((_input: string, init?: RequestInit) => {
      const transport = init?.signal as AbortSignal
      return Promise.resolve({ transport } as unknown as Response)
    })
    const r = await sendResendable('/api/chat/slots/s?before=5', { signal: controller.signal }, send)
    const transport = (r as unknown as { transport: AbortSignal }).transport
    expect(transport.aborted).toBe(false)
    controller.abort(new DOMException('deadline', 'TimeoutError'))
    expect(transport.aborted).toBe(true)
    expect((transport.reason as DOMException).name).toBe('TimeoutError')
  })

  it('a write is never sent again', async () => {
    void api.sendChat('hello', 'slot-1').catch(() => undefined)
    await settle()
    const posts = () => calls.filter(c => c.method === 'POST')
    expect(posts()).toHaveLength(1)
    resendReadsAfterReconnect()
    await settle()
    expect(posts()).toHaveLength(1)
    expect(posts()[0].signal?.aborted ?? false).toBe(false)
  })
})
