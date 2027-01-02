/**
 * Reads take turns, so a send always finds a free connection.
 *
 * A browser opens six connections to the gateway. Slow re-reads (worker lists,
 * the board, the roster) used to hold all six, and a send then waited in the
 * browser's queue until the composer's timer gave up on it.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { api } from './client'
import { FRONT_READ_GATE_WIDTH, READ_GATE_WIDTH, __resetReadGateForTests, asFrontRead, gatedRead } from './readGate'
import { readCrewWorkers, resetCrewWorkersPoll } from '../lib/crewWorkersPoll'
import { fetchSlots } from '../store/dashboardSlice'
import { switchSlot } from '../store/chatSlice'
import { createTestStore } from '../test/helpers'
import { claimOutageBanner, getTransportOutage, isOutageMessage } from './transportHealth'
import { friendlyErrText } from './apiError'

interface Call { url: string; method: string; answer: (r: Response) => void; fail: (e: unknown) => void }
let calls: Call[] = []

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
/** Let the promise chains between an answer and the next read's start run. */
const settle = () => new Promise(resolve => setTimeout(resolve, 0))
const reads = () => calls.filter(c => c.method === 'GET').length

beforeEach(() => {
  calls = []
  __resetReadGateForTests()
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => new Promise<Response>((answer, fail) => {
    calls.push({ url: String(url), method: (init?.method ?? 'GET').toUpperCase(), answer, fail })
  })))
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('reads to the gateway', () => {
  it('go out at most four at a time, and a send goes out past them at once', async () => {
    const lists = Array.from({ length: 6 }, (_, i) => api.crewWorkers(`root-${i}`).catch(() => undefined))
    expect(reads()).toBe(READ_GATE_WIDTH)

    void api.sendChat('hello', 'slot-1')
    expect(calls.at(-1)).toMatchObject({ method: 'POST', url: '/api/chat?ws=1' })
    expect(reads()).toBe(READ_GATE_WIDTH)

    // One answer arrives whole: the next read in line takes its place.
    calls[0].answer(json({ workers: [] }))
    await settle()
    expect(reads()).toBe(READ_GATE_WIDTH + 1)
    expect(calls.at(-1)?.url).toContain('root-4')

    for (const call of calls) call.answer(json({ workers: [] }))
    await settle()
    for (const call of calls) call.answer(json({ workers: [] }))
    await Promise.all(lists)
    expect(reads()).toBe(6)
  })

  it('a read still in line when the relay refuses the ones ahead is held, not sent', async () => {
    const relay429 = () => new Response('{"reason":"rate_limited"}', { status: 429, headers: { 'Retry-After': '30' } })
    const lists = Array.from({ length: 6 }, (_, i) => api.crewWorkers(`root-${i}`).catch(() => undefined))
    expect(reads()).toBe(READ_GATE_WIDTH)
    for (const call of calls) call.answer(relay429())
    await Promise.all(lists)
    expect(reads()).toBe(READ_GATE_WIDTH)
  })

  it('a read the relay refused waits; a write refused the same way keeps its plain sentence', async () => {
    onTestFinished(claimOutageBanner())
    const relay429 = () => new Response('{"reason":"rate_limited"}', { status: 429 })
    const read = api.crewWorkers('root').catch((e: Error) => e.message)
    calls[0].answer(relay429())
    const readMessage = await read
    const relaySentence = friendlyErrText(429, '{"reason":"rate_limited"}')
    expect(relaySentence).toContain('Kiro relay')
    expect(readMessage).toBe(`${relaySentence} Waiting for your Crew to answer.`)
    expect(isOutageMessage(getTransportOutage(), readMessage as string)).toBe(true)
    const write = api.channelCreate('topic', []).catch((e: Error) => e.message)
    await settle()
    calls.at(-1)!.answer(relay429())
    const writeMessage = await write
    expect(writeMessage).toBe(relaySentence)
    expect(isOutageMessage(getTransportOutage(), writeMessage as string)).toBe(false)
  })

  it('a read refused with a bodiless 503 keeps its bare status and records no message', async () => {
    onTestFinished(claimOutageBanner())
    const read = api.crewWorkers('root').catch((e: Error) => e.message)
    calls[0].answer(new Response('', { status: 503 }))
    expect(await read).toBe('HTTP 503')
    expect(getTransportOutage()?.messages).toEqual([])
    const write = api.channelCreate('topic', []).catch((e: Error) => e.message)
    await settle()
    calls.at(-1)!.answer(new Response('', { status: 503 }))
    expect(await write).toBe('HTTP 503')
  })

  it('a failed read gives its place to the next one', async () => {
    for (let i = 0; i < 5; i++) void api.crewWorkers(`root-${i}`).catch(() => undefined)
    expect(reads()).toBe(4)
    calls[1].fail(new TypeError('Failed to fetch'))
    await settle()
    expect(reads()).toBe(5)
  })

  it('worker lists keep their own cap of two inside the four, and nothing is left waiting', async () => {
    resetCrewWorkersPoll()
    const lists = Array.from({ length: 5 }, (_, i) => readCrewWorkers(`root-${i}`))
    await settle()
    const boards = Array.from({ length: 4 }, (_, i) => api.crewBoard(`c-${i}`).catch(() => undefined))
    await settle()
    const out = (part: string) => calls.filter(c => c.url.includes(part)).length
    expect(out('/crew-workers')).toBe(2)
    expect(out('/api/crew-board')).toBe(2)

    for (let round = 0; round < 10; round++) {
      for (const call of calls) call.answer(json(call.url.includes('/crew-workers') ? { workers: [] } : { items: [] }))
      await settle()
    }
    await Promise.all([...lists, ...boards])
    expect(out('/crew-workers')).toBe(5)
    expect(out('/api/crew-board')).toBe(4)
  })
})

describe('gatedRead', () => {
  const never = () => new Promise<Response>(() => {})

  it('holds its place until the body has arrived, not only the headers', async () => {
    let finish!: () => void
    const body = new ReadableStream<Uint8Array>({ start(controller) { finish = () => controller.close() } })
    for (let i = 0; i < READ_GATE_WIDTH - 1; i++) void gatedRead('/api/x', null, never)
    void gatedRead('/api/x', null, () => Promise.resolve(new Response(body)))
    const started = vi.fn(never)
    void gatedRead('/api/x', null, started)
    await settle()
    expect(started).not.toHaveBeenCalled()
    finish()
    await settle()
    expect(started).toHaveBeenCalledTimes(1)
  })

  it('a read aborted while it waits is never sent', async () => {
    for (let i = 0; i < READ_GATE_WIDTH; i++) void gatedRead('/api/x', null, never)
    const controller = new AbortController()
    const started = vi.fn(never)
    const waiting = gatedRead('/api/x', controller.signal, started)
    controller.abort()
    await expect(waiting).rejects.toMatchObject({ name: 'AbortError' })
    expect(started).not.toHaveBeenCalled()
  })

  it('counts each origin on its own', () => {
    for (let i = 0; i < READ_GATE_WIDTH; i++) void gatedRead('/api/x', null, never)
    const other = vi.fn(never)
    void gatedRead('http://127.0.0.1:5999/api/x', null, other)
    expect(other).toHaveBeenCalledTimes(1)
  })

  it('a read whose start returns no promise rejects and gives its place back', async () => {
    let finish!: (r: Response) => void
    for (let i = 0; i < READ_GATE_WIDTH - 1; i++) void gatedRead('/api/x', null, never)
    void gatedRead('/api/x', null, () => new Promise<Response>(resolve => { finish = resolve }))
    const broken = gatedRead('/api/x', null, () => undefined as unknown as Promise<Response>)
    const started = vi.fn(never)
    void gatedRead('/api/x', null, started)
    finish(new Response(null))
    await expect(broken).rejects.toBeInstanceOf(TypeError)
    await settle()
    expect(started).toHaveBeenCalledTimes(1)
  })

  it('a front read takes the next free place, ahead of reads that queued before it', async () => {
    const finish: Array<(r: Response) => void> = []
    for (let i = 0; i < READ_GATE_WIDTH; i++) void gatedRead('/api/x', null, () => new Promise<Response>(resolve => { finish.push(resolve) }))
    void asFrontRead(() => gatedRead('/api/x', null, never))
    const order: string[] = []
    const queue = (name: string) => () => { order.push(name); return never() }
    void gatedRead('/api/x', null, queue('ordinary-1'))
    void gatedRead('/api/x', null, queue('ordinary-2'))
    void asFrontRead(() => gatedRead('/api/x', null, queue('front-1')))
    void asFrontRead(() => gatedRead('/api/x', null, queue('front-2')))
    // The place kept for a front read is taken, so the next one waits like any other.
    expect(order).toEqual([])

    for (const answer of finish) answer(new Response(null))
    await settle()
    // Three front reads are out, which leaves one place for the ordinary ones.
    expect(order).toEqual(['front-1', 'front-2', 'ordinary-1'])
  })

  it('a read started after asFrontRead has returned waits in the ordinary line', async () => {
    let finish!: (r: Response) => void
    for (let i = 0; i < READ_GATE_WIDTH - 1; i++) void gatedRead('/api/x', null, never)
    void gatedRead('/api/x', null, () => new Promise<Response>(resolve => { finish = resolve }))
    const order: string[] = []
    void gatedRead('/api/x', null, () => { order.push('ordinary'); return never() })
    const late = asFrontRead(() => Promise.resolve()).then(() => gatedRead('/api/x', null, () => { order.push('late'); return never() }))
    void late
    await settle()
    finish(new Response(null))
    await settle()
    expect(order).toEqual(['ordinary'])
  })

  it('a front read aborted while it waits is never sent, and the next one in line still goes', async () => {
    let finish!: (r: Response) => void
    let finishFront!: (r: Response) => void
    for (let i = 0; i < READ_GATE_WIDTH - 1; i++) void gatedRead('/api/x', null, never)
    void gatedRead('/api/x', null, () => new Promise<Response>(resolve => { finish = resolve }))
    void asFrontRead(() => gatedRead('/api/x', null, () => new Promise<Response>(resolve => { finishFront = resolve })))
    const controller = new AbortController()
    const dropped = vi.fn(never)
    const waiting = asFrontRead(() => gatedRead('/api/x', controller.signal, dropped))
    const next = vi.fn(never)
    void gatedRead('/api/x', null, next)
    controller.abort()
    await expect(waiting).rejects.toMatchObject({ name: 'AbortError' })
    finishFront(new Response(null))
    finish(new Response(null))
    await settle()
    expect(dropped).not.toHaveBeenCalled()
    expect(next).toHaveBeenCalledTimes(1)
  })
})

describe('a read a person is waiting on', () => {
  /** Fill the gate and queue three ordinary reads behind it. */
  const fillAndQueue = () => {
    for (let i = 0; i < READ_GATE_WIDTH + 3; i++) void api.crewWorkers(`root-${i}`).catch(() => undefined)
    expect(reads()).toBe(READ_GATE_WIDTH)
  }

  it('opening a chat reads its page at once, past four background reads and the ones queued behind them', () => {
    fillAndQueue()
    void createTestStore().dispatch(switchSlot('chat-1-100'))
    expect(reads()).toBe(FRONT_READ_GATE_WIDTH)
    expect(calls.at(-1)?.url).toContain('/api/chat/slots/chat-1-100?')
  })

  it('opening a chat while another front read is out takes the next free place', async () => {
    fillAndQueue()
    void asFrontRead(() => api.crewWorkers('front').catch(() => undefined))
    void createTestStore().dispatch(switchSlot('chat-1-100'))
    expect(reads()).toBe(FRONT_READ_GATE_WIDTH)

    calls[0].answer(json({ workers: [] }))
    await settle()
    expect(reads()).toBe(FRONT_READ_GATE_WIDTH + 1)
    expect(calls.at(-1)?.url).toContain('/api/chat/slots/chat-1-100?')
  })

  it('the session list keeps its place in the ordinary line, so the folders asked for before it still answer first', async () => {
    fillAndQueue()
    void createTestStore().dispatch(fetchSlots())

    calls[0].answer(json({ workers: [] }))
    await settle()
    expect(reads()).toBe(READ_GATE_WIDTH + 1)
    expect(calls.at(-1)?.url).toContain('root-4')
  })
})
