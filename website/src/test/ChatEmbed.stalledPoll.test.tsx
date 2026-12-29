/**
 * ChatEmbed's failing poll on a page already shown: a short outage stays
 * silent, a long one flags the page as stale (no longer "running") with a
 * retry, and the failing poll backs off instead of hitting the endpoint every
 * second forever.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, fireEvent } from '@testing-library/react'
import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import type { ChatMessage } from '../types'
import { resetEmbedRecoveryForTests } from '../app-sdk/embedSendRecovery'

const mockGet = vi.fn()
const mockPost = vi.fn()

vi.mock('../app-sdk/index', () => ({
  // The question-card poll is answered here so mockGet counts transcript reads only.
  useAppApi: () => ({ get: (p: string, ...a: unknown[]) => (p.endsWith('/question') ? Promise.resolve({ pending: [] }) : mockGet(p, ...a)), post: mockPost }),
  useAppInfo: () => ({ name: 'test-app', version: '0', permissions: { api: ['/api/chat'], events: [] } }),
}))

vi.mock('../app-sdk/ChatMessageList', () => ({
  default: React.forwardRef(function MockList(
    { running, messages, transcript }: { running: boolean; messages: ChatMessage[]; transcript?: { announcement?: string } },
    ref: React.Ref<unknown>,
  ) {
    React.useImperativeHandle(ref, () => ({ scrollToBottom: vi.fn() }), [])
    return (
      <div
        data-testid="chat-message-list"
        data-running={String(running)}
        data-tail-role={messages[messages.length - 1]?.role ?? ''}
        data-announcement={transcript?.announcement ?? ''}
        data-rows={messages.map(m => `${m.role}${m.meta?.optimistic ? '*' : ''}:${m.content}`).join('|')}
      />
    )
  }),
}))

import ChatEmbed, {
  EMBED_MISSING_RECHECK_MS,
  EMBED_STALL_MS,
  EMBED_STALL_POLL_MAX_MS,
  embedMissingOutageMs,
  embedOutageMs,
  embedPollInterval,
} from '../app-sdk/ChatEmbed'
import { ApiError } from '../api/apiError'

/** What the app API client throws for the slot route's 404 and a 500. */
const slotNotFound = () => new ApiError(404, 'API 404: {"error":"slot not found","code":"slot_not_found"}')
const serverError = () => new ApiError(500, 'API 500: {"error":"internal error"}')

/** The poll's own delay for a healthy page (running or idle). */
const cadence = (running: boolean) =>
  embedPollInterval({ status: 'success', data: { running }, dataUpdatedAt: 0, errorUpdatedAt: 0 }, 0) as number

/** Timed reads a running page's poll makes after the 404 stall until it
 *  stops, from its own schedule (the mocks answer at once). Bounded by the
 *  span the test advances, so a poll that never stops counts wrong instead of
 *  spinning. */
function recheckReads(): number {
  const missing = { status: 'error', data: { running: true }, error: slotNotFound(), dataUpdatedAt: 0, errorUpdatedAt: 0 }
  let reads = 0
  const end = EMBED_MISSING_RECHECK_MS + EMBED_STALL_POLL_MAX_MS
  for (let t = EMBED_STALL_MS, wait = embedPollInterval(missing, t, false, t); wait !== false && t + wait <= end; wait = embedPollInterval(missing, t, false, t)) {
    t += wait
    reads++
  }
  return reads
}

const RUNNING_PAGE = {
  messages: [{ role: 'user', content: 'hi', ts: 1 }],
  running: true,
  title: 'Demo',
  has_more: false,
}

let queryClient: QueryClient

async function mount() {
  await act(async () => {
    render(
      <QueryClientProvider client={queryClient}>
        <ChatEmbed slotKey="slot-1" />
      </QueryClientProvider>,
    )
  })
  await act(async () => { await vi.advanceTimersByTimeAsync(100) })
}

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

beforeEach(() => {
  vi.clearAllMocks()
  resetEmbedRecoveryForTests()
  mockPost.mockResolvedValue({})
  Element.prototype.scrollIntoView = vi.fn()
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-10-13T12:00:00Z'))
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})

afterEach(() => {
  queryClient.clear()
  vi.useRealTimers()
})

describe('ChatEmbed stalled poll', () => {
  it('keeps a single failed poll silent', async () => {
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockRejectedValueOnce(new Error('blip')).mockResolvedValue(RUNNING_PAGE)
    await mount()
    await advance(1000)
    expect(mockGet).toHaveBeenCalledTimes(2)
    expect(screen.queryByTestId('chat-embed-stalled')).toBeNull()
    expect(screen.getByText('streaming')).toBeInTheDocument()
  })

  it('flags a page whose poll keeps failing as stale, not running', async () => {
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockRejectedValue(new Error('gateway down'))
    await mount()
    expect(screen.getByText('streaming')).toBeInTheDocument()
    await advance(EMBED_STALL_MS + 2000)
    expect(screen.getByTestId('chat-embed-stalled')).toBeInTheDocument()
    expect(screen.queryByText('streaming')).toBeNull()
    expect(screen.getByTestId('chat-message-list').dataset.running).toBe('false')
  })

  it('backs the failing poll off instead of polling every second', async () => {
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockRejectedValue(new Error('gateway down'))
    await mount()
    await advance(60_000)
    // At the 1s running cadence a minute of outage would be ~60 reads.
    expect(mockGet.mock.calls.length).toBeLessThan(20)
  })

  it('drops the live caret: a stale half-written reply renders as settled', async () => {
    const page = { ...RUNNING_PAGE, messages: [...RUNNING_PAGE.messages, { role: 'streaming', content: 'part', ts: 2 }] }
    mockGet.mockResolvedValueOnce(page).mockRejectedValue(new Error('gateway down'))
    await mount()
    expect(screen.getByTestId('chat-message-list').dataset.tailRole).toBe('streaming')
    await advance(EMBED_STALL_MS + 2000)
    expect(screen.getByTestId('chat-message-list').dataset.tailRole).toBe('assistant')
  })

  it('does not announce a stale half-written reply as a finished one', async () => {
    // The stall relabels the streaming tail as settled and drops `running`; the
    // live region must not take that for the turn landing.
    const page = { ...RUNNING_PAGE, messages: [...RUNNING_PAGE.messages, { role: 'streaming', content: 'part', ts: 2 }] }
    mockGet.mockResolvedValueOnce(page).mockRejectedValue(new Error('gateway down'))
    await mount()
    await advance(EMBED_STALL_MS + 2000)
    expect(screen.getByTestId('chat-message-list').dataset.tailRole).toBe('assistant')
    expect(screen.getByTestId('chat-message-list').dataset.announcement).toBe('')
  })

  it('times the outage from its first failure, not from a success long before', async () => {
    // The poll pauses while the tab is hidden, so the last success can be far
    // older than the first failure; one failed read on return is not a stall.
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockRejectedValueOnce(new Error('blip')).mockResolvedValue(RUNNING_PAGE)
    await mount()
    vi.setSystemTime(Date.now() + 10 * 60_000)
    await advance(1000)
    expect(mockGet).toHaveBeenCalledTimes(2)
    expect(screen.queryByTestId('chat-embed-stalled')).toBeNull()
    expect(screen.getByText('streaming')).toBeInTheDocument()
    // ...and the next read goes out on the running cadence, not the ceiling.
    await advance(1000)
    expect(mockGet).toHaveBeenCalledTimes(3)
  })

  it('mutes the header dot while stalled instead of showing it idle', async () => {
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockRejectedValue(new Error('gateway down'))
    await mount()
    const dot = () => document.querySelector('span.rounded-full') as HTMLElement
    expect(dot().className).toContain('bg-ok')
    await advance(EMBED_STALL_MS + 2000)
    expect(dot().className).toContain('bg-muted')
    expect(dot().className).not.toContain('bg-accent')
    expect(dot().className).not.toContain('bg-ok')
  })

  it('marks Reconnect busy while its read is in flight', async () => {
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockRejectedValue(new Error('gateway down'))
    await mount()
    await advance(EMBED_STALL_MS + 2000)
    const button = screen.getByRole('button', { name: 'Reconnect' })
    expect(button).not.toBeDisabled()
    expect(button).toHaveAttribute('aria-busy', 'false')
    let fail: (e: Error) => void = () => {}
    mockGet.mockReturnValueOnce(new Promise((_, reject) => { fail = reject }))
    await act(async () => { fireEvent.click(button) })
    // React Query batches its notifications on a zero-delay timer.
    await advance(10)
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('aria-busy', 'true')
    await act(async () => { fail(new Error('still down')) })
    await advance(50)
    expect(button).not.toBeDisabled()
    expect(button).toHaveAttribute('aria-busy', 'false')
  })

  it('announces the notice again when a Reconnect read fails', async () => {
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockRejectedValue(new Error('gateway down'))
    await mount()
    await advance(EMBED_STALL_MS + 2000)
    const before = screen.getByTestId('chat-embed-stalled')
    const callsBefore = mockGet.mock.calls.length
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Reconnect' })) })
    await advance(50)
    expect(mockGet.mock.calls.length).toBe(callsBefore + 1)
    const after = screen.getByTestId('chat-embed-stalled')
    // A fresh role="alert" node is what makes a screen reader read it again.
    expect(after).not.toBe(before)
    expect(after).toHaveAttribute('role', 'alert')
    expect(screen.getByRole('button', { name: 'Reconnect' })).not.toBeDisabled()
  })

  it('keeps an optimistic send after the settled stale reply, and sending stays enabled', async () => {
    const page = { ...RUNNING_PAGE, messages: [...RUNNING_PAGE.messages, { role: 'streaming', content: 'part', ts: 2 }] }
    mockGet.mockResolvedValueOnce(page).mockRejectedValue(new Error('gateway down'))
    mockPost.mockReturnValue(new Promise(() => {}))
    await mount()
    await advance(EMBED_STALL_MS + 2000)
    expect(screen.getByTestId('chat-embed-stalled')).toBeInTheDocument()
    await act(async () => {
      fireEvent.change(screen.getByLabelText('Chat message'), { target: { value: 'are you there' } })
    })
    const send = screen.getByLabelText('Send message')
    expect(send).not.toBeDisabled()
    await act(async () => { fireEvent.click(send) })
    expect(mockPost).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('chat-message-list').dataset.rows)
      .toBe('user:hi|assistant:part|user*:are you there')
  })

  it('speaks a send made during a stall, not the half-written reply above it', async () => {
    const page = { ...RUNNING_PAGE, messages: [...RUNNING_PAGE.messages, { role: 'streaming', content: 'part', ts: 2 }] }
    mockGet.mockResolvedValueOnce(page).mockRejectedValue(new Error('gateway down'))
    mockPost.mockReturnValue(new Promise(() => {}))
    await mount()
    await advance(EMBED_STALL_MS + 2000)
    await act(async () => {
      fireEvent.change(screen.getByLabelText('Chat message'), { target: { value: 'are you there' } })
    })
    await act(async () => { fireEvent.click(screen.getByLabelText('Send message')) })
    expect(screen.getByTestId('chat-message-list').dataset.announcement).toBe('You: are you there')
  })

  it('re-checks a slot that answers 404 slowly once the stall is reported, then stops when the re-check window ends', async () => {
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockRejectedValue(slotNotFound())
    await mount()
    // Up to the stall point, counted from the first 404 a second in, the run
    // keeps the running cadence...
    await advance(EMBED_STALL_MS)
    // One read per running cadence from mount: the page, then a 404 each tick after.
    expect(mockGet.mock.calls.length).toBe(EMBED_STALL_MS / cadence(true) + 1)
    expect(screen.queryByTestId('chat-embed-stalled')).toBeNull()
    await advance(2000)
    expect(screen.getByTestId('chat-embed-stalled')).toBeInTheDocument()
    // ...then it re-checks on its back-off until the re-check window ends...
    const atStall = mockGet.mock.calls.length
    await advance(EMBED_MISSING_RECHECK_MS + EMBED_STALL_POLL_MAX_MS)
    const atEnd = mockGet.mock.calls.length
    expect(atEnd - atStall).toBe(recheckReads())
    // ...and once the window ends no timed read follows, over several ceilings.
    await advance(EMBED_STALL_POLL_MAX_MS * 5)
    expect(mockGet.mock.calls.length).toBe(atEnd)
    expect(screen.getByTestId('chat-embed-stalled')).toBeInTheDocument()
  })

  it.each([
    ['9 s of 404', 0, 9000],
    ['12 s of 404', 0, 12_000],
    ['10 s of failed fetches, then 12 s of 404', 10_000, 12_000],
  ])('reads the slot again and clears the notice once it answers after %s (a tab restored late)', async (_, offlineMs, missingMs) => {
    const start = Date.now()
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockImplementation(() => {
      const t = Date.now() - start
      if (t < offlineMs) return Promise.reject(new TypeError('Failed to fetch'))
      if (t < offlineMs + missingMs) return Promise.reject(slotNotFound())
      return Promise.resolve(RUNNING_PAGE)
    })
    await mount()
    await advance(offlineMs + missingMs + EMBED_STALL_POLL_MAX_MS * 2)
    expect(screen.queryByTestId('chat-embed-stalled')).toBeNull()
    expect(screen.getByText('streaming')).toBeInTheDocument()
    // Back on the running cadence.
    const back = mockGet.mock.calls.length
    await advance(cadence(true) * 10)
    expect(mockGet.mock.calls.length).toBe(back + 10)
  })

  it('keeps backing a 500 run off up to the ceiling, without stopping', async () => {
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockRejectedValue(serverError())
    await mount()
    await advance(EMBED_STALL_POLL_MAX_MS * 2)
    const atCeiling = mockGet.mock.calls.length
    await advance(EMBED_STALL_POLL_MAX_MS * 4 + 100)
    expect(mockGet.mock.calls.length).toBe(atCeiling + 4)
  })

  it('polls again on its cadence after Reconnect reads a slot that answered 404', async () => {
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockRejectedValue(slotNotFound())
    await mount()
    await advance(EMBED_STALL_MS + 2000)
    const stopped = mockGet.mock.calls.length
    mockGet.mockResolvedValue(RUNNING_PAGE)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Reconnect' })) })
    await advance(100)
    expect(mockGet.mock.calls.length).toBe(stopped + 1)
    expect(screen.queryByTestId('chat-embed-stalled')).toBeNull()
    await advance(1000)
    expect(mockGet.mock.calls.length).toBe(stopped + 2)
  })

  it('clears the notice when Reconnect succeeds', async () => {
    mockGet.mockResolvedValueOnce(RUNNING_PAGE).mockRejectedValue(new Error('gateway down'))
    await mount()
    await advance(EMBED_STALL_MS + 2000)
    expect(screen.getByTestId('chat-embed-stalled')).toBeInTheDocument()
    mockGet.mockResolvedValue({ ...RUNNING_PAGE, running: false })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Reconnect' })) })
    await advance(100)
    expect(screen.queryByTestId('chat-embed-stalled')).toBeNull()
  })
})

describe('embedPollInterval', () => {
  const ok = (running: boolean) => ({ status: 'success', data: { running }, dataUpdatedAt: 0, errorUpdatedAt: 0 })
  const failing = { status: 'error', data: { running: true }, dataUpdatedAt: 0, errorUpdatedAt: 0 }

  it('uses the running and idle cadence while healthy', () => {
    expect(embedPollInterval(ok(true), 0)).toBe(1000)
    expect(embedPollInterval(ok(false), 0)).toBe(5000)
  })

  it('keeps the cadence until the stall, then waits as long as the outage, up to the ceiling', () => {
    expect(embedPollInterval(failing, 500)).toBe(1000)
    expect(embedPollInterval(failing, EMBED_STALL_MS - 1)).toBe(1000)
    expect(embedPollInterval(failing, 12_000)).toBe(12_000)
    expect(embedPollInterval(failing, 600_000)).toBe(EMBED_STALL_POLL_MAX_MS)
  })

  it('backs a 404 off on its stop clock from the stall, and stops when the re-check window ends', () => {
    const missing = { ...failing, error: slotNotFound() }
    expect(embedPollInterval(missing, 0)).toBe(1000)
    expect(embedPollInterval(missing, EMBED_STALL_MS - 1)).toBe(1000)
    expect(embedPollInterval(missing, 0, false, EMBED_STALL_MS)).toBe(EMBED_STALL_MS)
    expect(embedPollInterval(missing, 0, true, EMBED_STALL_MS)).toBe(EMBED_STALL_MS)
    expect(embedPollInterval({ ...missing, data: undefined }, 0, false, EMBED_STALL_MS)).toBe(EMBED_STALL_MS)
    expect(embedPollInterval(missing, 0, false, EMBED_MISSING_RECHECK_MS - 1)).toBe(EMBED_STALL_POLL_MAX_MS)
    expect(embedPollInterval(missing, 0, false, EMBED_MISSING_RECHECK_MS)).toBe(false)
    expect(embedPollInterval(missing, 0, true, EMBED_MISSING_RECHECK_MS)).toBe(false)
    expect(embedPollInterval({ ...missing, data: undefined }, 0, false, EMBED_MISSING_RECHECK_MS)).toBe(false)
  })

  it('backs a 500 off past the stall as before, and a success after a 404 polls again', () => {
    const broken = { ...failing, error: serverError() }
    expect(embedPollInterval(broken, 0, false, EMBED_STALL_MS)).toBe(1000)
    expect(embedPollInterval(broken, 12_000)).toBe(12_000)
    expect(embedPollInterval(broken, 600_000)).toBe(EMBED_STALL_POLL_MAX_MS)
    expect(embedPollInterval({ ...ok(true), error: slotNotFound() }, 0)).toBe(1000)
    expect(embedPollInterval({ ...ok(false), error: slotNotFound() }, 0, true)).toBe(15_000)
  })
})

describe('embedMissingOutageMs', () => {
  const at = (status: string, error: unknown, errorUpdatedAt: number) => ({ status, error, dataUpdatedAt: 0, errorUpdatedAt })

  it('counts only a run of 404s, kept through a retry pending and ended by another failure or a success', () => {
    const runs = new Map()
    expect(embedMissingOutageMs(runs, 'k', at('error', serverError(), 1000))).toBe(0)
    expect(embedMissingOutageMs(runs, 'k', at('error', serverError(), 20_000))).toBe(0)
    expect(embedMissingOutageMs(runs, 'k', at('error', slotNotFound(), 25_000))).toBe(0)
    expect(embedMissingOutageMs(runs, 'k', at('pending', slotNotFound(), 25_000))).toBe(0)
    expect(embedMissingOutageMs(runs, 'k', at('error', slotNotFound(), 35_000))).toBe(EMBED_STALL_MS)
    expect(embedMissingOutageMs(runs, 'k', at('error', serverError(), 40_000))).toBe(0)
    expect(embedMissingOutageMs(runs, 'k', at('error', slotNotFound(), 45_000))).toBe(0)
    expect(embedMissingOutageMs(runs, 'k', { status: 'success', dataUpdatedAt: 46_000, errorUpdatedAt: 45_000 })).toBe(0)
    expect(runs.size).toBe(0)
  })
})

describe('embedOutageMs', () => {
  const err = (dataUpdatedAt: number, errorUpdatedAt: number) => ({ status: 'error', dataUpdatedAt, errorUpdatedAt })

  it('starts at zero for a key that never succeeded', () => {
    const runs = new Map()
    expect(embedOutageMs(runs, 'k', err(0, 1_791_900_000_000))).toBe(0)
    expect(embedOutageMs(runs, 'k', err(0, 1_791_900_004_000))).toBe(4000)
  })

  it('measures from the first failure of the run and resets on success', () => {
    const runs = new Map()
    expect(embedOutageMs(runs, 'k', err(1000, 600_000))).toBe(0)
    expect(embedOutageMs(runs, 'k', err(1000, 615_000))).toBe(15_000)
    expect(embedOutageMs(runs, 'k', { status: 'success', dataUpdatedAt: 616_000, errorUpdatedAt: 615_000 })).toBe(0)
    expect(embedOutageMs(runs, 'k', err(616_000, 620_000))).toBe(0)
  })
})
