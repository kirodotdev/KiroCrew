/**
 * A change to a chat the gateway is still rebuilding after a start is asked for again, in
 * the order it was asked first, and never where asking twice would answer for the person.
 *
 * The gateway answers `409 session_loading`: the chat exists and nothing was done.
 * Time moves only by fake timers.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from './client'
import { SESSION_LOADING_WAIT_MS } from './sessionLoading'
import { SEND_ABORT_MS, abortPendingSends, holdForStop, sendTurn } from '../chat-core/transport/sendTurn'

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
const loading = () => json(409, { error: 'Session is still loading', code: 'session_loading' })

/** What reached the gateway, in order, and which of it was carried out. */
let asked: string[] = []
let done: string[] = []
/** The chats that are not back yet. */
let away = new Set<string>()
/** Asks to answer by hand: the next ones wait here, as many as `holds` says. */
let held: Array<(r: Response) => void> = []
let holds = 0

beforeEach(() => {
  asked = []
  done = []
  away = new Set(['chat-1'])
  held = []
  holds = 0
  vi.useFakeTimers()
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const path = String(url).split('?')[0]
    const body = init?.body ? JSON.parse(String(init.body)) as Record<string, unknown> : {}
    const named = path.startsWith('/api/chat/slots/') ? decodeURIComponent(path.split('/')[4]) : String(body.slot ?? '')
    const what = `${init?.method ?? 'GET'} ${path}${typeof body.message === 'string' ? ` ${body.message}` : ''}`
    asked.push(what)
    if (holds > 0) { holds -= 1; return new Promise<Response>(resolve => { held.push(resolve) }) }
    if (away.has(named)) return loading()
    done.push(what)
    return json(200, { ok: true })
  }))
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const soon = () => vi.advanceTimersByTimeAsync(0)

describe('a change to a chat that is still loading', () => {
  it('is made again until the chat takes it', async () => {
    const pin = api.setSlotPin('chat-1', true)
    await soon()
    expect([asked.length, done]).toEqual([1, []])
    away.clear()
    await vi.runAllTimersAsync()
    await expect(pin).resolves.toEqual({ ok: true })
    expect(done).toEqual(['PATCH /api/chat/slots/chat-1/pin'])
  })

  it('fails with the gateway\'s own refusal once the wait is used up', async () => {
    const pin = api.setSlotPin('chat-1', true).catch((e: { status?: number; message: string }) => [e.status, e.message])
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS + 5_000)
    await expect(pin).resolves.toEqual([409, 'Session is still loading'])
    expect(asked.length).toBeLessThan(25)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('leaves every other refusal, and every other chat, alone', async () => {
    const waits = api.setSlotPin('chat-1', true)
    await soon()
    await expect(api.setSlotPin('chat-2', true)).resolves.toEqual({ ok: true })
    holds = 1
    const busy = api.setSlotPin('chat-3', true).catch((e: { status?: number }) => e.status)
    await soon()
    held[0](json(409, { error: 'busy', code: 'slot_busy' }))
    await expect(busy).resolves.toBe(409)
    away.clear()
    await vi.runAllTimersAsync()
    await waits
    expect(done).toEqual(['PATCH /api/chat/slots/chat-2/pin', 'PATCH /api/chat/slots/chat-1/pin'])
  })

  it('never repeats an approval, or an approval mode', async () => {
    away.add('')
    const once = [api.chatMode('trust', 'chat-1'), api.approveChatSlot('chat-1', 'allow')]
    for (const answer of once) await expect(answer).rejects.toMatchObject({ status: 409 })
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS)
    expect(asked).toHaveLength(2)
  })
})

describe('what is asked of one loading chat', () => {
  const send = (message: string, stopHold?: AbortController) => sendTurn({ message, slot: 'chat-1', ...(stopHold ? { stopHold } : {}) })

  it('arrives in the order it was asked, across a refusal', async () => {
    const first = send('first')
    await soon()
    // The chat is back before the second is asked, and the first is still between two asks.
    away.clear()
    const second = send('second')
    const pinned = api.setSlotPin('chat-1', true)
    await soon()
    expect(done).toEqual([])
    await vi.runAllTimersAsync()
    await expect(Promise.all([first, second])).resolves.toMatchObject([{ status: 'dispatched' }, { status: 'dispatched' }])
    await pinned
    expect(done).toEqual(['POST /api/chat first', 'POST /api/chat second', 'PATCH /api/chat/slots/chat-1/pin'])
  })

  it('keeps that order when the later one is refused first', async () => {
    holds = 2
    const first = send('first')
    const second = send('second')
    await soon()
    away.clear()
    held[1](loading())
    await vi.advanceTimersByTimeAsync(5_000)
    // It waits for the one ahead of it, which has no answer yet.
    expect(done).toEqual([])
    held[0](loading())
    await vi.runAllTimersAsync()
    await Promise.all([first, second])
    expect(done).toEqual(['POST /api/chat first', 'POST /api/chat second'])
  })

  it('a Stop ends a send still waiting its turn, as one that never left', async () => {
    const first = send('first')
    await soon()
    const second = send('second', holdForStop('chat-1'))
    await soon()
    expect(abortPendingSends('chat-1')).toBe(true)
    await expect(second).resolves.toMatchObject({ status: 'response-late', unsent: true })
    away.clear()
    await vi.runAllTimersAsync()
    await first
    expect(done).toEqual(['POST /api/chat first'])
  })

  it('a wait for its turn is not on a send\'s own deadline', async () => {
    const first = send('first')
    await soon()
    const second = send('second')
    await vi.advanceTimersByTimeAsync(SEND_ABORT_MS * 2)
    away.clear()
    await vi.runAllTimersAsync()
    await expect(Promise.all([first, second])).resolves.toMatchObject([{ status: 'dispatched' }, { status: 'dispatched' }])
  })
})
