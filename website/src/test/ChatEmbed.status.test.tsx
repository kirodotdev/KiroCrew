import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ChatPanelStatus } from '../app-sdk/ChatPanel'

const mockGet = vi.fn()
const host = vi.hoisted(() => ({ active: true }))

vi.mock('../app-sdk/index', () => ({
  useAppApi: () => ({ get: (p: string, ...a: unknown[]) => (p.endsWith('/question') ? Promise.resolve({ pending: [] }) : mockGet(p, ...a)), post: vi.fn() }),
  useAppInfo: () => ({ name: 'test-app', version: '0', active: host.active, permissions: { api: ['/api/chat'], events: [] } }),
}))

// The list draws what it is handed: its count is the rows on screen.
vi.mock('../app-sdk/ChatMessageList', () => ({
  default: ({ messages, transcript }: {
    messages: unknown[]
    transcript?: {
      aboveRows?: React.ReactNode
      earlier?: { hasMore: boolean; onLoad: () => void }
    }
  }) => (
    <div data-testid="chat-message-list" data-count={messages.length}>
      {transcript?.aboveRows}
      {transcript?.earlier?.hasMore && (
        <button data-testid="load-earlier-messages" onClick={transcript.earlier.onLoad}>earlier</button>
      )}
    </div>
  ),
}))

import ChatEmbed, { EMBED_MISSING_RECHECK_MS, EMBED_STALL_MS, EMBED_STALL_POLL_MAX_MS, embedOutageMs, embedPollInterval, embedStatusOutageMs } from '../app-sdk/ChatEmbed'

const row = (role: string, mid: string | undefined) => ({ role, content: mid ?? 'x', ts: '2026-12-04T03:00:00+00:00', ...(mid ? { meta: { mid } } : {}) })
const page = (...messages: unknown[]) => ({ messages, running: false, title: 'T' })

/** How late `answerLater` answers each read. */
const READ_LATENCY_MS = 100

/** Idle timed reads after the 404 stall until the poll stops, from its own
 *  schedule: every read lands READ_LATENCY_MS after the delay before it, so
 *  the stall read is the first idle tick at or past EMBED_STALL_MS. Bounded by
 *  the span the test advances, so a poll that never stops counts wrong
 *  instead of spinning. */
function idleRecheckReads(idle: number): number {
  const missing = { status: 'error', error: Object.assign(new Error('not found'), { status: 404 }), dataUpdatedAt: 0, errorUpdatedAt: 0 }
  const tick = idle + READ_LATENCY_MS
  const end = Math.ceil(EMBED_STALL_MS / tick) * tick + EMBED_MISSING_RECHECK_MS + EMBED_STALL_POLL_MAX_MS
  let reads = 0
  for (let t = Math.ceil(EMBED_STALL_MS / tick) * tick, wait = embedPollInterval(missing, t, false, t); wait !== false && t + wait <= end; wait = embedPollInterval(missing, t, false, t)) {
    t += wait + READ_LATENCY_MS
    reads++
  }
  return reads
}

let queryClient: QueryClient
function mount(ui: React.ReactElement) {
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>)
}
function recorder() {
  const seen: ChatPanelStatus[] = []
  return { seen, onStatus: (s: ChatPanelStatus) => { seen.push(s) }, last: () => seen.at(-1) }
}
const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(0) })
/** A read that answers 100 ms after it is sent, as a real request does. */
const answerLater = (answer: (res: (v: unknown) => void, rej: (e: unknown) => void) => void) =>
  new Promise((res, rej) => { setTimeout(() => answer(res, rej), READ_LATENCY_MS) })
/** Advances in 50 ms acts, so a read still out at an act's end commits its pending state. */
async function step(ms: number) {
  for (let t = 0; t < ms; t += 50) await act(async () => { await vi.advanceTimersByTimeAsync(50) })
}

beforeEach(() => {
  vi.clearAllMocks()
  host.active = true
  vi.useFakeTimers()
  Element.prototype.scrollIntoView = vi.fn()
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('ChatEmbed onStatus', () => {
  it('reads opening until the page loads, then shown with the ids of the rows it drew', async () => {
    let answer: (v: unknown) => void = () => {}
    mockGet.mockImplementationOnce(() => new Promise(res => { answer = res }))
    const r = recorder()
    mount(<ChatEmbed slotKey="slot-1" onStatus={r.onStatus} />)
    await settle()
    expect(r.seen).toEqual([{ state: 'opening' }])
    await act(async () => { answer(page(row('user', 'm-1'), row('assistant', undefined), row('assistant', 'm-2'))) })
    await settle()
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1', 'm-2'] })
    expect(screen.getByTestId('chat-message-list').getAttribute('data-count')).toBe('3')
  })

  it('reports a new row once, and not again when the next read changes nothing', async () => {
    mockGet.mockResolvedValue(page(row('user', 'm-1')))
    const r = recorder()
    mount(<ChatEmbed slotKey="slot-1" onStatus={r.onStatus} />)
    await settle()
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1'] })
    mockGet.mockResolvedValue(page(row('user', 'm-1'), row('assistant', 'm-2')))
    await act(async () => { await queryClient.refetchQueries() })
    await settle()
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1', 'm-2'] })
    const calls = r.seen.length
    await act(async () => { await queryClient.refetchQueries() })
    await settle()
    expect(r.seen.length).toBe(calls)
  })

  it('says failed with the load error for a read that fails, and gone for one that answers 404', async () => {
    mockGet.mockRejectedValueOnce(Object.assign(new Error('gateway down'), { status: 500 }))
    const bad = recorder()
    const { unmount } = mount(<ChatEmbed slotKey="slot-bad" onStatus={bad.onStatus} />)
    await settle()
    expect(bad.last()).toEqual({ state: 'failed', error: expect.any(String) })
    expect(screen.getByTestId('chat-embed-load-error').textContent).toContain((bad.last() as { error: string }).error)
    const calls = bad.seen.length
    mockGet.mockRejectedValueOnce(Object.assign(new Error('gateway down'), { status: 500 }))
    await act(async () => { await queryClient.refetchQueries() })
    await settle()
    expect(bad.seen.length).toBe(calls)
    unmount()
    mockGet.mockRejectedValueOnce(Object.assign(new Error('not found'), { status: 404 }))
    const gone = recorder()
    mount(<ChatEmbed slotKey="slot-gone" onStatus={gone.onStatus} />)
    await settle()
    expect(gone.last()).toEqual({ state: 'gone' })
  })

  it('says gone once a shown session\'s poll has answered 404 for the stall window, and not before', async () => {
    mockGet.mockResolvedValueOnce(page(row('user', 'm-1'))).mockRejectedValue(Object.assign(new Error('not found'), { status: 404 }))
    const r = recorder()
    mount(<ChatEmbed slotKey="slot-1" onStatus={r.onStatus} />)
    await settle()
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1'] })
    await act(async () => { await vi.advanceTimersByTimeAsync(6000) })
    expect(mockGet.mock.calls.length).toBeGreaterThan(1)
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1'] })
    await act(async () => { await vi.advanceTimersByTimeAsync(EMBED_STALL_MS + 2000) })
    expect(r.last()).toEqual({ state: 'gone' })
  })

  it('says gone when a wider read has answered 404 for the stall window, and not before', async () => {
    mockGet
      .mockResolvedValueOnce({ ...page(row('user', 'm-1')), has_more: true })
      .mockRejectedValue(Object.assign(new Error('not found'), { status: 404 }))
    const r = recorder()
    mount(<ChatEmbed slotKey="slot-1" onStatus={r.onStatus} />)
    await settle()
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1'] })

    await act(async () => { fireEvent.click(screen.getByTestId('load-earlier-messages')) })
    await settle()
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1'] })
    await act(async () => { await vi.advanceTimersByTimeAsync(6000) })
    expect(mockGet.mock.calls.length).toBeGreaterThan(2)
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1'] })

    await act(async () => { await vi.advanceTimersByTimeAsync(EMBED_STALL_MS + 2000) })
    expect(r.last()).toEqual({ state: 'gone' })
  })

  it('holds failed while a retry of the failed first read is out, and moves to shown when one succeeds', async () => {
    mockGet.mockImplementation(() => answerLater((_, rej) => rej(Object.assign(new Error('gateway down'), { status: 500 }))))
    const r = recorder()
    mount(<ChatEmbed slotKey="slot-1" onStatus={r.onStatus} />)
    await step(12_000)
    expect(mockGet.mock.calls.length).toBeGreaterThan(2)
    expect(r.seen).toEqual([{ state: 'opening' }, { state: 'failed', error: expect.any(String) }])
    mockGet.mockImplementation(() => answerLater(res => res(page(row('user', 'm-1')))))
    await step(12_000)
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1'] })
  })

  it('holds gone while a retry of a first read that answered 404 is out', async () => {
    mockGet.mockImplementation(() => answerLater((_, rej) => rej(Object.assign(new Error('not found'), { status: 404 }))))
    const r = recorder()
    mount(<ChatEmbed slotKey="slot-1" onStatus={r.onStatus} />)
    await step(12_000)
    expect(mockGet.mock.calls.length).toBeGreaterThan(2)
    expect(r.seen).toEqual([{ state: 'opening' }, { state: 'gone' }])
  })

  it('says gone, and stops retrying once the re-check window ends, when a wider read keeps answering 404 at request latency', async () => {
    mockGet
      .mockImplementationOnce(() => answerLater(res => res({ ...page(row('user', 'm-1')), has_more: true })))
      .mockImplementation(() => answerLater((_, rej) => rej(Object.assign(new Error('not found'), { status: 404 }))))
    const r = recorder()
    mount(<ChatEmbed slotKey="slot-1" onStatus={r.onStatus} />)
    await step(200)
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1'] })
    await act(async () => { fireEvent.click(screen.getByTestId('load-earlier-messages')) })
    await step(EMBED_MISSING_RECHECK_MS + EMBED_STALL_POLL_MAX_MS)
    const stopped = mockGet.mock.calls.length
    const first = r.seen.findIndex(s => s.state === 'gone')
    expect(first).toBeGreaterThan(0)
    expect(r.seen.slice(first)).toEqual([{ state: 'gone' }])
    await step(EMBED_STALL_POLL_MAX_MS * 3)
    expect(mockGet.mock.calls.length).toBe(stopped)
  })

  it('keeps polling past one 404 that follows a long 500 outage, then stops when the 404s outlast the re-check window', async () => {
    let answer: { status: number } = { status: 500 }
    mockGet
      .mockImplementationOnce(() => answerLater(res => res(page(row('user', 'm-1')))))
      .mockImplementation(() => answerLater((_r, rej) => rej(Object.assign(new Error('refused'), answer))))
    const r = recorder()
    mount(<ChatEmbed slotKey="slot-1" onStatus={r.onStatus} />)
    await step(EMBED_STALL_MS + 2000)
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1'] })
    answer = { status: 404 }
    // The outage already passed the stall, so the first 404 is gone at once, as before.
    for (let t = 0; t < EMBED_STALL_POLL_MAX_MS && r.last()?.state !== 'gone'; t += 50) await step(50)
    expect(r.last()).toEqual({ state: 'gone' })
    const firstMissing = mockGet.mock.calls.length
    await step(EMBED_STALL_POLL_MAX_MS + 1000)
    expect(mockGet.mock.calls.length).toBeGreaterThan(firstMissing)
    await step(EMBED_MISSING_RECHECK_MS)
    const stopped = mockGet.mock.calls.length
    await step(EMBED_STALL_POLL_MAX_MS * 3)
    expect(mockGet.mock.calls.length).toBe(stopped)
    expect(r.last()).toEqual({ state: 'gone' })
  })

  it('says gone at once, re-checks a first read that keeps answering 404 slowly, then stops', async () => {
    mockGet.mockImplementation(() => answerLater((_r, rej) => rej(Object.assign(new Error('not found'), { status: 404 }))))
    const r = recorder()
    mount(<ChatEmbed slotKey="slot-1" onStatus={r.onStatus} />)
    await step(200)
    expect(r.seen).toEqual([{ state: 'opening' }, { state: 'gone' }])
    await step(EMBED_STALL_MS + 5000)
    const atStall = mockGet.mock.calls.length
    // One read per idle cadence, from the first answer until the run reaches the stall.
    const idle = embedPollInterval({ status: 'success', data: { running: false }, dataUpdatedAt: 0, errorUpdatedAt: 0 }, 0) as number
    expect(atStall).toBe(EMBED_STALL_MS / idle + 1)
    // Then the back-off's re-checks, each a read latency late, until the window ends.
    await step(EMBED_MISSING_RECHECK_MS + EMBED_STALL_POLL_MAX_MS)
    const stopped = mockGet.mock.calls.length
    expect(stopped - atStall).toBe(idleRecheckReads(idle))
    await step(EMBED_STALL_POLL_MAX_MS * 3)
    expect(mockGet.mock.calls.length).toBe(stopped)
    expect(r.seen).toEqual([{ state: 'opening' }, { state: 'gone' }])
  })

  it.each([
    ['without', undefined],
    ['with', () => {}],
  ])('keeps the poll cadence %s onStatus while a first read keeps failing at request latency', async (_, onStatus) => {
    mockGet.mockImplementation(() => answerLater((_r, rej) => rej(Object.assign(new Error('gateway down'), { status: 500 }))))
    mount(<ChatEmbed slotKey="slot-1" onStatus={onStatus} />)
    await step(40_000)
    // A no-data 500 keeps the base cadence rather than entering the stall back-off.
    expect(mockGet.mock.calls.length).toBeGreaterThanOrEqual(7)
  })

  it('reads opening, not the last slot\'s rows, until the new slot\'s page loads', async () => {
    mockGet.mockResolvedValueOnce(page(row('user', 'm-a')))
    const r = recorder()
    const view = mount(<ChatEmbed slotKey="slot-a" onStatus={r.onStatus} />)
    await settle()
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-a'] })
    let answer: (v: unknown) => void = () => {}
    mockGet.mockImplementationOnce(() => new Promise(res => { answer = res }))
    view.rerender(<QueryClientProvider client={queryClient}><ChatEmbed slotKey="slot-b" onStatus={r.onStatus} /></QueryClientProvider>)
    await settle()
    expect(r.last()).toEqual({ state: 'opening' })
    await act(async () => { answer(page(row('user', 'm-b'))) })
    await settle()
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-b'] })
  })

  it('does not repeat an unchanged status when the host page comes back', async () => {
    mockGet.mockResolvedValue(page(row('user', 'm-1')))
    const r = recorder()
    const view = mount(<ChatEmbed slotKey="slot-1" onStatus={r.onStatus} />)
    await settle()
    expect(r.last()).toEqual({ state: 'shown', mids: ['m-1'] })
    const before = r.seen.length
    const again = () => view.rerender(<QueryClientProvider client={queryClient}><ChatEmbed slotKey="slot-1" onStatus={r.onStatus} /></QueryClientProvider>)
    host.active = false
    again()
    host.active = true
    again()
    await settle()
    expect(r.seen.length).toBe(before)
  })

  it('keeps the embed up when the callback throws', async () => {
    mockGet.mockResolvedValue(page(row('user', 'm-1')))
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    mount(<ChatEmbed slotKey="slot-1" onStatus={() => { throw new Error('app bug') }} />)
    await settle()
    expect(screen.getByTestId('chat-message-list')).toBeInTheDocument()
    expect(warn).toHaveBeenCalledWith('ChatEmbed: onStatus threw', expect.any(Error))
  })
})

describe('embedStatusOutageMs', () => {
  const err = (errorUpdatedAt: number) => ({ status: 'error', dataUpdatedAt: 0, errorUpdatedAt })
  const pending = (errorUpdatedAt: number) => ({ status: 'pending', dataUpdatedAt: 0, errorUpdatedAt })

  it('keeps the run through a pending retry, where the poll\'s reading starts a new one', () => {
    const poll = new Map()
    const status = new Map()
    for (const runs of [poll, status]) expect(embedOutageMs(runs, 'k', err(1000))).toBe(0)
    expect(embedOutageMs(poll, 'k', pending(1000))).toBe(0)
    expect(embedStatusOutageMs(status, 'k', pending(1000))).toBe(0)
    expect(embedOutageMs(poll, 'k', err(12_000))).toBe(0)
    expect(embedStatusOutageMs(status, 'k', err(12_000))).toBe(11_000)
    expect(embedStatusOutageMs(status, 'k', { status: 'success', dataUpdatedAt: 13_000, errorUpdatedAt: 12_000 })).toBe(0)
    expect(embedStatusOutageMs(status, 'k', pending(12_000))).toBe(0)
  })
})
