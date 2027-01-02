/**
 * The hover peek on a chat link to a local file (`markdown/filePeek.tsx`):
 * unless `dashboard.feature_previews.link_peeks` is off, a link the probe confirmed as a
 * file, carrying a line reference, shows the lines around that line once the
 * pointer rests on it or keyboard focus lands on it. The read is the gateway's
 * own `/api/file-read` with the line window from #40480, asked for the lines
 * shown and no more; an intentional refusal leaves the link as it is, while a
 * failed read shows a passive notice inside the panel.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { MORE_BELOW_MASK } from '../hooks/useScrollEdges'
import { LinkUnfurlCtx } from '../components/markdown/contexts'
import { FILE_PEEK_CLOSE_MS, FILE_PEEK_OPEN_MS, useFilePeek } from '../components/markdown/filePeek'
import {
  fetchFilePeek, FILE_PEEK_LINES, FILE_PEEK_STALE_MS, FILE_PEEK_TIMEOUT_MS, filePeekFallbackWindow, filePeekPathKey,
  filePeekQueryKey, filePeekWindow,
} from '../components/markdown/filePeekRead'
import { queryClient } from '../api/queryClient'
import { isRelayedPane } from '../lib/basePath'
import { __resetPathKindCache } from '../hooks/usePathKind'
import SubagentCompletionCard from '../pages/chat/SubagentCompletionCard'
import WorkflowCompletionCard from '../pages/chat/WorkflowCompletionCard'
import { createTranscriptRenderers, type TranscriptRendererOptions } from '../pages/chat/transcriptRenderers'
import { createCrewWindowRenderers, crewWindowSlot } from '../pages/chat/crew-window/crewWindowRenderers'
import { mergeRenderers, resolveRenderer, type MessageRenderContext, type MessageRenderer } from '../app-sdk/messageRenderers'
import type { ChatMessage } from '../types'
import type { RootState } from '../store'
import { createTestStore, renderWithProviders } from './helpers'
import { isKindsRequest, kindsRequestPaths, kindsResponse } from './pathKindStub'

vi.mock('../lib/basePath', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/basePath')>(),
  isRelayedPane: vi.fn(() => false),
}))

const FILE = '/home/me/repo/src/app.ts'
const TOTAL = 40
/** Line `n` of the stubbed file: markdown and HTML in it must render as text. */
const lineText = (n: number) => `line ${n} **not bold** <b>not html</b>`

const mouse = { pointerType: 'mouse' }
const realFetch = globalThis.fetch

/** A request that never answers. It settles only when its signal aborts, and
 *  then rejects with the signal's reason, as `fetch` and a body read do. */
function stalled(init?: RequestInit): Promise<never> {
  return new Promise((_, reject) => {
    const signal = init?.signal
    signal?.addEventListener('abort', () => reject(signal.reason), { once: true })
  })
}

/** The gateway as the peek sees it: the probe confirms FILE, and file-read
 *  answers the window it was asked for (status and headers per `answer`). */
function stubGateway({ status = 200, headers = true, binary = false, cutAfter, cap, truncated = false, total = TOTAL, outcomes, line = lineText, path = FILE, readGate, signals }: {
  status?: number
  headers?: boolean
  binary?: boolean
  /** The gateway's window cap stops the body after this many lines (`X-Window-Truncated`). */
  cutAfter?: number
  /** The gateway's window character cap, as `_line_window` applies it: whole
   *  lines with their newlines are kept until one would cross it, and a window
   *  whose first line alone crosses it is an empty body with `X-Line-Start: 0`. */
  cap?: number
  /** The body the window was cut from hit the gateway's read cap (`X-Truncated`). */
  truncated?: boolean
  /** Number of lines in the stubbed file. */
  total?: number
  /** Per-read status, transport failure, or a request that never answers, consumed in order. */
  outcomes?: Array<number | Error | 'stall'>
  /** The text of line `n` of the stubbed file. */
  line?: (n: number) => string
  /** The path the probe confirms as a file. */
  path?: string
  /** An optional gate for a numbered file read. */
  readGate?: (read: number) => Promise<void>
  /** Collect the abort signal for each file read. */
  signals?: AbortSignal[]
} = {}) {
  const reads: URL[] = []
  globalThis.fetch = vi.fn(async (url: unknown, init?: RequestInit) => {
    if (isKindsRequest(url, init)) return kindsResponse(kindsRequestPaths(init), p => (p === path ? 'file' : null))
    const u = new URL(String(url), 'http://dashboard.test')
    if (u.pathname !== '/api/file-read') return new Response('', { status: 404 })
    if (init?.signal) signals?.push(init.signal)
    reads.push(u)
    await readGate?.(reads.length)
    const outcome = outcomes?.shift()
    if (outcome === 'stall') return stalled(init)
    if (outcome instanceof Error) return Promise.reject(outcome)
    if (binary) return Promise.resolve(new Response('', { status: 200, headers: { 'X-File-Binary': 'true' } }))
    const start = Number(u.searchParams.get('start') ?? 1)
    const wanted = Math.min(total, Number(u.searchParams.get('end') ?? total))
    let end = cutAfter != null ? Math.min(wanted, start + cutAfter - 1) : wanted
    if (cap != null) {
      let used = 0
      for (let n = start; n <= end; n += 1) {
        used += line(n).length + 1
        if (used > cap) { end = n - 1; break }
      }
    }
    const empty = end < start
    const body = empty ? '' : Array.from({ length: end - start + 1 }, (_, i) => line(start + i)).join('\n') + '\n'
    const h: Record<string, string> = headers
      ? { 'X-Line-Start': String(empty ? 0 : start), 'X-Line-End': String(empty ? 0 : end), 'X-Line-Total': String(total) }
      : {}
    if (end < wanted) h['X-Window-Truncated'] = 'true'
    if (truncated) h['X-Truncated'] = 'true'
    // A refusal carries no body or window headers on the real gateway; the
    // status test sends a whole valid window with them, so the status alone
    // is what refuses the card.
    return Promise.resolve(new Response(body, { status: outcome ?? status, headers: h }))
  }) as unknown as typeof fetch
  return reads
}

/** The `dashboard.feature_previews.link_peeks` switch as the shared config query answers it. */
function setLinkPeeks(on: boolean) {
  act(() => { queryClient.setQueryData(['kirocrewConfig'], { dashboard: { feature_previews: { link_peeks: on } } }) })
}

/** Forget every cached peek read; the switch shares the client, so put it back. */
function clearPeekCache() {
  queryClient.clear()
  setLinkPeeks(true)
}

/** Rest the mouse on `el` for the peek's pause. */
function rest(el: Element, ms = FILE_PEEK_OPEN_MS) {
  fireEvent.pointerOver(el, mouse)
  act(() => { vi.advanceTimersByTime(ms) })
}
/** Let the probe batch, the read and react-query's notifier (all on timers)
 *  settle; far shorter than the peek's own pause. */
const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(20) })
/** Settle the shared read and then the read from the cited line it may lead
 *  to: the second starts only once the first answer has rendered. */
const flushBoth = async () => { await flush(); await flush() }
/** The `start` and `end` each file read asked for, in order. */
const ranges = (reads: URL[]) => reads.map(u => [u.searchParams.get('start'), u.searchParams.get('end')])
/** The text of the panel's rows, and of its tinted rows, as `"<n> <line>"`
 *  without the gutter's padding. */
const panelRows = () => Array.from(screen.getByTestId('file-peek-lines').children, el => el.textContent?.trimStart())
const tintedRows = () => Array.from(
  screen.getByTestId('file-peek-panel').querySelectorAll('[data-peek-line="ref"]'),
  el => el.textContent?.trimStart(),
)
/** Rows `from` through `to` of the stubbed file as the panel draws them. */
const fileRows = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => `${from + i} ${lineText(from + i)}`)
/** The gateway's window character cap (`_FILE_READ_WINDOW_MAX_CHARS`). */
const WINDOW_CAP = 4096

/** A message with one file link; the open handler is what lets the probe run.
 *  `slotKey` is the chat the transcript belongs to, as the chat page passes it:
 *  a link whose host names no chat gets no peek, so every render names one. */
function renderLink(href = `${FILE}:20`, onFileOpen = vi.fn(), slotKey: string | null = 'chat-1') {
  render(<MarkdownRenderer content={`Look at [app.ts](${href}) first.`} onFileOpen={onFileOpen} slotKey={slotKey ?? undefined} />)
  return onFileOpen
}

/** One anchor wired as `MdAnchor` wires the hook, for a context the renderer
 *  does not expose: a streaming message. */
function PeekProbe() {
  const peek = useFilePeek({ path: FILE, line: 20 }, 'probe-peek', 'chat-1')
  return <><a ref={peek.ref} href={`${FILE}:20`} {...peek.handlers}>app.ts</a>{peek.panel}</>
}

beforeEach(() => {
  vi.mocked(isRelayedPane).mockReset().mockReturnValue(false)
  vi.useFakeTimers()
  setLinkPeeks(true)
})
afterEach(() => {
  cleanup()
  globalThis.fetch = realFetch
  __resetPathKindCache()
  queryClient.clear()
  vi.useRealTimers()
})

describe('filePeekWindow', () => {
  it('puts the referenced line a third of the way down and starts at 1 near the top', () => {
    expect(filePeekWindow(20)).toEqual({ start: 16, end: 27 })
    expect(filePeekWindow(2)).toEqual({ start: 1, end: FILE_PEEK_LINES })
    expect(filePeekWindow(1)).toEqual({ start: 1, end: FILE_PEEK_LINES })
    expect(filePeekWindow(20, 30)).toEqual({ start: 20, end: 30 })
    expect(filePeekWindow(20, 27)).toEqual({ start: 16, end: 27 })
    expect(filePeekWindow(2, 12)).toEqual({ start: 1, end: 12 })
    expect(filePeekWindow(2, 13)).toEqual({ start: 2, end: 13 })
    expect(filePeekWindow(20)).toEqual({ start: 16, end: 27 })
    expect(filePeekWindow(20, 5)).toEqual({ start: 16, end: 27 })
  })

  it('starts the fallback window at the first cited line and holds at least the usual window', () => {
    expect(filePeekFallbackWindow(20)).toEqual({ start: 20, end: 31 })
    expect(filePeekFallbackWindow(20, 25)).toEqual({ start: 20, end: 31 })
    expect(filePeekFallbackWindow(20, 35)).toEqual({ start: 20, end: 35 })
    expect(filePeekFallbackWindow(20, 5)).toEqual({ start: 20, end: 31 })
    expect(filePeekFallbackWindow(0)).toEqual({ start: 1, end: FILE_PEEK_LINES })
  })
})

describe('the read', () => {
  it.each([
    { name: '5xx', response: () => new Response('server error', { status: 503 }), rejects: 'file peek: HTTP 503' },
    { name: '429', response: () => new Response('slow down', { status: 429 }), rejects: 'file peek: HTTP 429' },
    { name: '4xx', response: () => new Response('refused', { status: 403 }), rejects: null },
    {
      name: 'binary',
      response: () => new Response('binary body', { status: 200, headers: { 'X-File-Binary': 'true' } }),
      rejects: null,
    },
    { name: 'missing X-Line-Start', response: () => new Response('whole file', { status: 200 }), rejects: null },
    {
      name: 'X-Redacted',
      response: () => new Response('redacted window', {
        status: 200,
        headers: { 'X-Line-Start': '16', 'X-Redacted': 'true' },
      }),
      rejects: null,
    },
  ])('cancels an unconsumed body for a $name answer', async ({ response: makeResponse, rejects }) => {
    const response = makeResponse()
    const cancel = vi.spyOn(response.body!, 'cancel')
    globalThis.fetch = vi.fn(() => Promise.resolve(response)) as unknown as typeof fetch
    const read = fetchFilePeek(FILE, filePeekWindow(20))
    if (rejects) await expect(read).rejects.toThrow(rejects)
    else await expect(read).resolves.toEqual({ ok: false, lines: [], start: 0 })
    expect(cancel).toHaveBeenCalledOnce()
  })

  it('does not cancel a response body it consumes', async () => {
    const response = new Response('line 16\nline 17\n', {
      status: 200,
      headers: { 'X-Line-Start': '16' },
    })
    const cancel = vi.spyOn(response.body!, 'cancel')
    globalThis.fetch = vi.fn(() => Promise.resolve(response)) as unknown as typeof fetch
    await expect(fetchFilePeek(FILE, filePeekWindow(20))).resolves.toEqual({
      ok: true,
      start: 16,
      lines: ['line 16', 'line 17'],
    })
    expect(cancel).not.toHaveBeenCalled()
  })

  it('allows more than two reads to remain in flight', async () => {
    const pending: Array<(response: Response) => void> = []
    const fetchMock = vi.fn(() => new Promise<Response>(resolve => { pending.push(resolve) }))
    globalThis.fetch = fetchMock as unknown as typeof fetch
    const range = filePeekWindow(20)
    const reads = Array.from({ length: 3 }, (_, i) => fetchFilePeek(`${FILE}${i}`, range))
    expect(fetchMock).toHaveBeenCalledTimes(3)
    for (const resolve of pending) {
      resolve(new Response('line 16\n', { status: 200, headers: { 'X-Line-Start': '16' } }))
    }
    await expect(Promise.all(reads)).resolves.toHaveLength(3)
  })

  it('shows nothing for a gateway that answers the whole file without the window headers', async () => {
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response('whole file\n', { status: 200 }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20))).toEqual({ ok: false, lines: [], start: 0 })
  })

  it('shows nothing for a 4xx answer even when it carries the window headers', async () => {
    // Everything but the status would make a card: the full window, headers and all.
    const body = Array.from({ length: 12 }, (_, i) => `line ${16 + i}`).join('\n') + '\n'
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response(body, { status: 403, headers: { 'X-Line-Start': '16', 'X-Line-End': '27' } }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20))).toEqual({ ok: false, lines: [], start: 0 })
  })

  it('returns a truncated window when it has lines, refuses an empty one, and leaves a complete window unmarked', async () => {
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response('line 16\nline 17\n', {
      status: 200, headers: { 'X-Line-Start': '16', 'X-Line-End': '17', 'X-Window-Truncated': 'true' },
    }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20))).toEqual({
      ok: true,
      start: 16,
      lines: ['line 16', 'line 17'],
      truncated: true,
    })

    // An over-long first line gives the truncated window no valid start or
    // whole lines, so no citation can render it; it stays marked cut, so a
    // link below that line can read again from its own line.
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response('', {
      status: 200, headers: { 'X-Line-Start': '0', 'X-Line-End': '0', 'X-Window-Truncated': 'true' },
    }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20))).toEqual({ ok: false, lines: [], start: 0, truncated: true })

    // A short file is still a valid cached window. The link that requested it
    // decides separately whether its citation is one of these lines.
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response('line 16\nline 17\nline 18\n', {
      status: 200, headers: { 'X-Line-Start': '16', 'X-Line-End': '18' },
    }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20))).toEqual({
      ok: true,
      start: 16,
      lines: ['line 16', 'line 17', 'line 18'],
    })
  })

  it('shows nothing for a window cut from a redacted body, whose lines are not numbered as the file is written', async () => {
    // A whole valid window with the headers; `X-Redacted` alone refuses the
    // card (the test fails with that check removed).
    const body = Array.from({ length: 12 }, (_, i) => `line ${16 + i}`).join('\n') + '\n'
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response(body, {
      status: 200, headers: { 'X-Line-Start': '16', 'X-Line-End': '27', 'X-Line-Total': '40', 'X-Redacted': 'true' },
    }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20))).toEqual({ ok: false, lines: [], start: 0 })
  })

  it('reads on behalf of the chat it was given, and keys the window on that chat', async () => {
    const fetchMock = vi.fn(() => Promise.resolve(new Response('', { status: 403 })))
    globalThis.fetch = fetchMock as unknown as typeof fetch
    await fetchFilePeek(FILE, filePeekWindow(20), undefined, 'chat-7')
    await fetchFilePeek(FILE, filePeekWindow(20))
    const urls = fetchMock.mock.calls.map(c => new URL(String((c as unknown[])[0]), 'http://dashboard.test'))
    expect(urls[0].searchParams.get('slot')).toBe('chat-7')
    expect(urls[1].searchParams.get('slot')).toBeNull()
    // Two chats never share a cached window: one the gateway refuses must not
    // show what another chat's hover put in the cache.
    expect(filePeekQueryKey(FILE, filePeekWindow(20), 'chat-7')).not.toEqual(filePeekQueryKey(FILE, filePeekWindow(20), 'chat-8'))
    expect(filePeekQueryKey(FILE, filePeekWindow(20), 'chat-7')).toEqual(['file-peek', FILE, 16, 27, 'chat-7'])
  })

  it('gives up stalled headers or body at the deadline and aborts the fetch', async () => {
    // Headers that never arrive.
    const headerSignals: AbortSignal[] = []
    globalThis.fetch = vi.fn((_url: unknown, init?: RequestInit) => {
      if (init?.signal) headerSignals.push(init.signal)
      return stalled(init)
    }) as unknown as typeof fetch
    const noHeaders = expect(fetchFilePeek(FILE, filePeekWindow(20))).rejects.toMatchObject({ name: 'TimeoutError' })
    await vi.advanceTimersByTimeAsync(FILE_PEEK_TIMEOUT_MS - 1)
    expect(headerSignals[0].aborted).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    await noHeaders
    expect(headerSignals[0].aborted).toBe(true)

    // Headers that arrive, then a body that never does: the same deadline.
    const bodySignals: AbortSignal[] = []
    globalThis.fetch = vi.fn((_url: unknown, init?: RequestInit) => {
      if (init?.signal) bodySignals.push(init.signal)
      return Promise.resolve({
        status: 200,
        ok: true,
        headers: new Headers({ 'X-Line-Start': '16' }),
        text: () => stalled(init),
      } as Response)
    }) as unknown as typeof fetch
    const noBody = expect(fetchFilePeek(FILE, filePeekWindow(20))).rejects.toMatchObject({ name: 'TimeoutError' })
    await vi.advanceTimersByTimeAsync(FILE_PEEK_TIMEOUT_MS - 1)
    expect(bodySignals[0].aborted).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    await noBody
    expect(bodySignals[0].aborted).toBe(true)
  })

  it('ends a read its caller aborts as an abort, not as a timeout', async () => {
    globalThis.fetch = vi.fn((_url: unknown, init?: RequestInit) => stalled(init)) as unknown as typeof fetch
    const caller = new AbortController()
    const read = expect(fetchFilePeek(FILE, filePeekWindow(20), caller.signal)).rejects.toMatchObject({ name: 'AbortError' })
    caller.abort()
    await read
  })
})

describe('file peek in a message', () => {
  it('waits for both path probes before peeking the split file', async () => {
    const pendingKinds = new Map<string, (kind: 'file' | 'missing') => void>()
    const reads: URL[] = []
    globalThis.fetch = vi.fn((url: unknown, init?: RequestInit) => {
      if (isKindsRequest(url, init)) {
        const paths = kindsRequestPaths(init)
        const literal = paths.find(path => path !== FILE)
        if (!literal) return Promise.resolve(kindsResponse(paths, path => (path === FILE ? 'file' : null)))
        return new Promise<Response>(resolve => {
          pendingKinds.set(literal, kind => {
            resolve(kindsResponse(paths, path => (
              path === FILE || (path === literal && kind === 'file') ? 'file' : null
            )))
          })
        })
      }
      const u = new URL(String(url), 'http://dashboard.test')
      if (u.pathname !== '/api/file-read') return Promise.resolve(new Response('', { status: 404 }))
      reads.push(u)
      const start = Number(u.searchParams.get('start'))
      const end = Number(u.searchParams.get('end'))
      const body = Array.from({ length: end - start + 1 }, (_, i) => lineText(start + i)).join('\n') + '\n'
      return Promise.resolve(new Response(body, {
        status: 200,
        headers: { 'X-Line-Start': String(start) },
      }))
    }) as unknown as typeof fetch
    const settle = async (path: string, kind: 'file' | 'missing') => {
      const resolve = pendingKinds.get(path)
      expect(resolve).toBeDefined()
      await act(async () => {
        resolve?.(kind)
        await vi.advanceTimersByTimeAsync(20)
      })
    }

    // Cache the split reading first, so the race is specifically the literal
    // filename probe still being unknown while the split path is already a file.
    renderLink(FILE)
    await flush()
    cleanup()

    const missingLiteral = `${FILE}:12`
    renderLink(missingLiteral)
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    act(() => { link.focus() })
    await flush()
    expect(reads).toHaveLength(0)
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    act(() => { link.blur() })
    rest(link)
    await flush()
    expect(reads).toHaveLength(0)
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()

    await settle(missingLiteral, 'missing')
    fireEvent.pointerOut(link, mouse)
    rest(link)
    await flush()
    expect(reads).toHaveLength(1)
    expect(screen.getByTestId('file-peek-title')).toHaveTextContent('app.ts:12')

    cleanup()
    clearPeekCache()
    const fileLiteral = `${FILE}:13`
    renderLink(fileLiteral)
    await flush()
    await settle(fileLiteral, 'file')
    const literalLink = screen.getByRole('link', { name: 'app.ts' })
    act(() => { literalLink.focus() })
    rest(literalLink)
    await flush()
    expect(reads).toHaveLength(1)
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
  })

  it('opens after the pause with the lines around the reference as plain text, the referenced line tinted, and the path to open', async () => {
    const reads = stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    expect(reads).toHaveLength(0)

    // Short of the pause nothing opens and nothing is read: a pointer crossing
    // the link costs no request.
    rest(link, FILE_PEEK_OPEN_MS - 1)
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(0)
    act(() => { vi.advanceTimersByTime(1) })
    await flush()

    // Exactly the lines shown were asked for: 12 around line 20.
    expect(reads).toHaveLength(1)
    expect(reads[0].searchParams.get('path')).toBe(FILE)
    expect(reads[0].searchParams.get('start')).toBe('16')
    expect(reads[0].searchParams.get('end')).toBe('27')

    const panel = screen.getByTestId('file-peek-panel')
    expect(screen.getByTestId('file-peek-title')).toHaveTextContent('app.ts:20')
    const pre = screen.getByTestId('file-peek-lines')
    expect(pre.tagName).toBe('PRE')
    expect(pre).toHaveTextContent('line 16')
    expect(pre).toHaveTextContent('line 27')
    expect(pre).not.toHaveTextContent('line 28')
    // Plain text: the markdown and HTML in the file are characters, not markup.
    expect(pre).toHaveTextContent('**not bold** <b>not html</b>')
    expect(pre.querySelector('strong, b')).toBeNull()
    const marked = panel.querySelectorAll('[data-peek-line="ref"]')
    expect(marked).toHaveLength(1)
    expect(marked[0]).toHaveTextContent('line 20')
    expect(screen.getByTestId('file-peek-path')).toHaveTextContent(FILE)
    expect(panel).toHaveTextContent('Click to open')
    // The body is content the click opens, not a description of the link.
    expect(link).not.toHaveAttribute('aria-describedby')
    expect(link).not.toHaveAttribute('title')
  })

  it('tints the whole range of a line-range reference', async () => {
    stubGateway()
    renderLink(`${FILE}:20-22`)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    const marked = screen.getByTestId('file-peek-panel').querySelectorAll('[data-peek-line="ref"]')
    expect(Array.from(marked, el => el.textContent)).toEqual([20, 21, 22].map(n => `${n} ${lineText(n)}`))
    expect(screen.getByTestId('file-peek-title')).toHaveTextContent('app.ts:20-22')
  })

  it('reads and tints every cited line when a range exceeds the usual window', async () => {
    const reads = stubGateway()
    renderLink(`${FILE}:20-30`)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()

    expect(reads).toHaveLength(1)
    expect(reads[0].searchParams.get('start')).toBe('20')
    const end = reads[0].searchParams.get('end')
    expect(end).toBe('30')
    expect(Number(end)).toBeGreaterThanOrEqual(30)
    expect(screen.getByTestId('file-peek-title')).toHaveTextContent('app.ts:20-30')
    const rows = Array.from(screen.getByTestId('file-peek-lines').children, el => el.textContent)
    const cited = Array.from(screen.getByTestId('file-peek-panel').querySelectorAll('[data-peek-line="ref"]'), el => el.textContent)
    const expected = Array.from({ length: 11 }, (_, i) => `${20 + i} ${lineText(20 + i)}`)
    expect(rows).toEqual(expected)
    expect(cited).toEqual(expected)
  })

  it('shows no panel when the gateway cannot hold a cited range whole', async () => {
    const reads = stubGateway({ cutAfter: 40, total: 80 })
    renderLink(`${FILE}:20-60`)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()

    expect(reads).toHaveLength(1)
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
  })

  it('shares a cut window with the citation it holds whole and reads the other from its first line, in either hover order', async () => {
    const content = `See [single](${FILE}:20) and [range](${FILE}:20-25).`
    const exercise = async (first: 'single' | 'range') => {
      const reads = stubGateway({ cutAfter: 7 })
      render(<MarkdownRenderer content={content} onFileOpen={vi.fn()} slotKey="chat-1" />)
      await flush()
      const second = first === 'single' ? 'range' : 'single'
      const assertResult = (name: 'single' | 'range') => {
        // The single line is held by the shared window, cut at 22; the range
        // is not, so it shows its own read from 20, cut at 26.
        expect(panelRows()).toEqual(name === 'single' ? fileRows(16, 22) : fileRows(20, 26))
        expect(tintedRows()).toEqual(name === 'single' ? fileRows(20, 20) : fileRows(20, 25))
      }

      const firstLink = screen.getByRole('link', { name: first })
      rest(firstLink)
      await flushBoth()
      assertResult(first)
      // A window cut after the whole citation costs the single link one read.
      expect(reads).toHaveLength(first === 'single' ? 1 : 2)
      fireEvent.pointerOut(firstLink, mouse)
      act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })

      rest(screen.getByRole('link', { name: second }))
      await flushBoth()
      assertResult(second)
      expect(ranges(reads)).toEqual([['16', '27'], ['20', '31']])
    }

    await exercise('single')
    cleanup()
    clearPeekCache()
    await exercise('range')
  })

  it('requires a capped body to hold the whole citation while still showing a held line', async () => {
    const reads = stubGateway({ total: 25, truncated: true })
    render(
      <MarkdownRenderer
        content={`See [range](${FILE}:20-30) and [single](${FILE}:20).`}
        onFileOpen={vi.fn()}
        slotKey="chat-1"
      />,
    )
    await flush()

    const range = screen.getByRole('link', { name: 'range' })
    rest(range)
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    fireEvent.pointerOut(range, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })

    rest(screen.getByRole('link', { name: 'single' }))
    await flush()
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('line 20')
    expect(reads).toHaveLength(2)
  })

  it('shows and tints the cited lines that exist when the range ends past the file', async () => {
    const reads = stubGateway({ total: 25 })
    renderLink(`${FILE}:20-30`)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()

    expect(reads).toHaveLength(1)
    expect(reads[0].searchParams.get('start')).toBe('20')
    expect(reads[0].searchParams.get('end')).toBe('30')
    expect(screen.getByTestId('file-peek-title')).toHaveTextContent('app.ts:20-30')
    const rows = Array.from(screen.getByTestId('file-peek-lines').children, el => el.textContent)
    const cited = Array.from(screen.getByTestId('file-peek-panel').querySelectorAll('[data-peek-line="ref"]'), el => el.textContent)
    const expected = Array.from({ length: 6 }, (_, i) => `${20 + i} ${lineText(20 + i)}`)
    expect(rows).toEqual(expected)
    expect(cited).toEqual(expected)
  })

  it('shares the usual window with a held range and separates a range beyond it', async () => {
    const exercise = async (last: 25 | 30) => {
      const reads = stubGateway()
      render(
        <MarkdownRenderer
          content={`See [single](${FILE}:20) and [range](${FILE}:20-${last}).`}
          onFileOpen={vi.fn()}
          slotKey="chat-1"
        />,
      )
      await flush()
      const single = screen.getByRole('link', { name: 'single' })
      rest(single)
      await flush()
      fireEvent.pointerOut(single, mouse)
      act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
      rest(screen.getByRole('link', { name: 'range' }))
      await flush()
      return reads
    }

    expect(await exercise(25)).toHaveLength(1)
    cleanup()
    clearPeekCache()
    expect(await exercise(30)).toHaveLength(2)
  })

  it('shares one cached window while validating each citation in either hover order', async () => {
    const content = `See [line 1](${FILE}:1) and [line 5](${FILE}:5).`
    const exercise = async (first: 'line 1' | 'line 5') => {
      const reads = stubGateway({ total: 2 })
      render(<MarkdownRenderer content={content} onFileOpen={vi.fn()} slotKey="chat-1" />)
      await flush()
      const second = first === 'line 1' ? 'line 5' : 'line 1'

      rest(screen.getByRole('link', { name: first }))
      await flush()
      if (first === 'line 1') expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('line 2')
      else expect(screen.queryByTestId('file-peek-panel')).toBeNull()
      fireEvent.pointerOut(screen.getByRole('link', { name: first }), mouse)
      act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })

      rest(screen.getByRole('link', { name: second }))
      await flush()
      if (second === 'line 1') expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('line 2')
      else expect(screen.queryByTestId('file-peek-panel')).toBeNull()
      expect(reads).toHaveLength(1)
    }

    await exercise('line 5')
    cleanup()
    clearPeekCache()
    await exercise('line 1')
  })

  it('reads once more from the cited line when long lines above it cut the shared window', async () => {
    const reads = stubGateway({ cap: WINDOW_CAP, line: n => (n < 5 ? 'x'.repeat(1500) : lineText(n)) })
    renderLink(`${FILE}:5`)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flushBoth()
    expect(ranges(reads)).toEqual([['1', '12'], ['5', '16']])
    expect(panelRows()).toEqual(fileRows(5, 16))
    expect(tintedRows()).toEqual(fileRows(5, 5))
  })

  it('reads once more from the cited line when one line above it alone empties the shared window', async () => {
    const reads = stubGateway({ cap: WINDOW_CAP, line: n => (n === 1 ? 'x'.repeat(5000) : lineText(n)) })
    renderLink(`${FILE}:3`)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flushBoth()
    expect(ranges(reads)).toEqual([['1', '12'], ['3', '14']])
    expect(panelRows()).toEqual(fileRows(3, 14))
    expect(tintedRows()).toEqual(fileRows(3, 3))
  })

  it('shows nothing, and reads no third time, when the cited line alone is over the cap', async () => {
    const reads = stubGateway({ cap: WINDOW_CAP, line: n => (n === 5 ? 'x'.repeat(5000) : lineText(n)) })
    renderLink(`${FILE}:5`)
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    rest(link)
    await flushBoth()
    expect(ranges(reads)).toEqual([['1', '12'], ['5', '16']])
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()

    fireEvent.pointerOut(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    rest(link)
    await flushBoth()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(2)
  })

  it('shows nothing when the read from the cited line is itself cut inside the cited range', async () => {
    const long = (n: number) => (n >= 16 && n <= 19 ? 'x'.repeat(1000) : n === 23 ? 'y'.repeat(4000) : lineText(n))
    const reads = stubGateway({ cap: WINDOW_CAP, line: long })
    renderLink(`${FILE}:20-25`)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flushBoth()
    // The shared window stops after 21, the range's own read after 22.
    expect(ranges(reads)).toEqual([['16', '27'], ['20', '31']])
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
  })

  it('reads once when the cut shared window already starts at the cited line', async () => {
    const reads = stubGateway({ cap: WINDOW_CAP, line: n => (n === 1 ? 'x'.repeat(5000) : lineText(n)) })
    const { unmount } = render(<MarkdownRenderer content={`See [top](${FILE}:1).`} onFileOpen={vi.fn()} slotKey="chat-1" />)
    await flush()
    rest(screen.getByRole('link', { name: 'top' }))
    await flushBoth()
    expect(ranges(reads)).toEqual([['1', '12']])
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    unmount()
    clearPeekCache()

    // A range longer than the usual window is asked for exactly.
    const exact = stubGateway({ cutAfter: 5 })
    renderLink(`${FILE}:20-35`)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flushBoth()
    expect(ranges(exact)).toEqual([['20', '35']])
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
  })

  it.each([
    { name: 'a 503', outcome: 503 },
    { name: 'a transport failure', outcome: new TypeError('network unavailable') },
    { name: 'its deadline', outcome: 'stall' as const },
  ])('shows the failure notice when the read from the cited line fails with $name', async ({ outcome }) => {
    const reads = stubGateway({ cutAfter: 3, outcomes: [200, outcome] })
    renderLink()
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flushBoth()
    if (outcome === 'stall') await act(async () => { await vi.advanceTimersByTimeAsync(FILE_PEEK_TIMEOUT_MS) })
    expect(ranges(reads)).toEqual([['16', '27'], ['20', '31']])
    expect(screen.getByTestId('file-peek-error')).toHaveTextContent('Preview failed to load')
    expect(screen.queryByTestId('file-peek-lines')).toBeNull()
  })

  it('keeps an aborted read from the cited line silent', async () => {
    const reads = stubGateway({ cutAfter: 3, outcomes: [200, new DOMException('aborted', 'AbortError')] })
    renderLink()
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flushBoth()
    expect(ranges(reads)).toEqual([['16', '27'], ['20', '31']])
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(screen.queryByTestId('file-peek-error')).toBeNull()
  })

  it('costs one read for two hovers of the same link, and leaves the click as it was', async () => {
    const reads = stubGateway()
    const onFileOpen = renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    rest(link)
    await flush()
    fireEvent.pointerOut(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    rest(link)
    await flush()
    expect(screen.getByTestId('file-peek-panel')).toBeInTheDocument()
    expect(reads).toHaveLength(1)

    fireEvent.click(link)
    expect(onFileOpen).toHaveBeenCalledWith(FILE, expect.objectContaining({ line: 20 }))
  })

  it('resets a closed peek without reading until the next hover', async () => {
    let version = 'old'
    const reads = stubGateway({ line: n => `${version} line ${n}` })
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })

    rest(link)
    await flush()
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('old line 20')
    expect(reads).toHaveLength(1)
    fireEvent.pointerOut(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()

    await act(async () => {
      await queryClient.resetQueries({ queryKey: filePeekPathKey(FILE) })
    })
    version = 'new'
    expect(reads).toHaveLength(1)

    rest(link)
    await flush()
    expect(reads).toHaveLength(2)
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('new line 20')
    expect(screen.getByTestId('file-peek-lines')).not.toHaveTextContent('old line 20')
  })

  it('refetches an open peek immediately and hides the panel while the new read is pending', async () => {
    let version = 'old'
    let releaseSecond!: () => void
    const secondRead = new Promise<void>(resolve => { releaseSecond = resolve })
    const reads = stubGateway({
      line: n => `${version} line ${n}`,
      readGate: read => read === 2 ? secondRead : Promise.resolve(),
    })
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })

    rest(link)
    await flush()
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('old line 20')
    expect(reads).toHaveLength(1)

    version = 'new'
    let reset = Promise.resolve()
    act(() => {
      reset = queryClient.resetQueries({ queryKey: filePeekPathKey(FILE) })
    })
    await flush()
    expect(reads).toHaveLength(2)
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()

    await act(async () => {
      releaseSecond()
      await reset
    })
    await flush()
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('new line 20')
    expect(screen.getByTestId('file-peek-lines')).not.toHaveTextContent('old line 20')
  })

  it('stays while the mouse crosses into the panel and closes after it leaves both', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    rest(link)
    await flush()
    const panel = screen.getByTestId('file-peek-panel')

    fireEvent.pointerOut(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS - 1) })
    fireEvent.pointerOver(panel, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS * 2) })
    expect(screen.getByTestId('file-peek-panel')).toBe(panel)

    fireEvent.pointerOut(panel, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
  })

  it('opens at once on keyboard focus, closes on Escape, and never opens on a press', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })

    act(() => { link.focus() })
    await flush()
    expect(screen.getByTestId('file-peek-panel')).toBeInTheDocument()
    // The press lands on the focused link and reaches the Escape stack's
    // document listener on the way down, as a real key press does.
    fireEvent.keyDown(link, { key: 'Escape' })
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    act(() => { link.blur() })

    fireEvent.pointerDown(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_OPEN_MS * 2) })
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
  })

  it('does not open while a mouse button is held, as when a selection is dragged across the link', async () => {
    const reads = stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })

    fireEvent.pointerOver(link, { ...mouse, buttons: 1 })
    act(() => { vi.advanceTimersByTime(FILE_PEEK_OPEN_MS * 2) })
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(0)

    fireEvent.pointerOut(link, { ...mouse, buttons: 1 })
    rest(link, FILE_PEEK_OPEN_MS * 2)
    await flush()
    expect(screen.getByTestId('file-peek-panel')).toBeInTheDocument()
    expect(reads).toHaveLength(1)
  })

  it('closes a focus-held peek on a press elsewhere that leaves focus on the link, and keeps it for a press in its panel', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    // A pane divider: its press neither moves focus nor bubbles.
    const divider = document.createElement('div')
    divider.addEventListener('pointerdown', (e) => { e.preventDefault(); e.stopPropagation() })
    document.body.appendChild(divider)
    try {
      act(() => { link.focus() })
      await flush()
      // A press inside the panel (a selection, its scrollbar) keeps it open.
      fireEvent.pointerDown(screen.getByTestId('file-peek-lines'), mouse)
      expect(screen.getByTestId('file-peek-panel')).toBeInTheDocument()

      fireEvent.pointerDown(divider, mouse)
      expect(document.activeElement).toBe(link)
      expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    } finally {
      divider.remove()
    }
  })

  it('keeps the Escape from a dialog only while a panel is on screen, not for a focused link that shows nothing', async () => {
    // A dialog or drawer holding the transcript closes on Escape at the document.
    const dialog = vi.fn()
    document.addEventListener('keydown', dialog)
    try {
      stubGateway({ status: 403 })
      renderLink()
      await flush()
      const link = screen.getByRole('link', { name: 'app.ts' })
      act(() => { link.focus() })
      await flush()
      // Focus opened the peek, the gateway refused the read: no panel, so the
      // Escape is the dialog's.
      expect(screen.queryByTestId('file-peek-panel')).toBeNull()
      fireEvent.keyDown(link, { key: 'Escape' })
      expect(dialog).toHaveBeenCalledTimes(1)
      act(() => { link.blur() })
      cleanup()
      clearPeekCache()

      // With a panel on screen the first Escape closes only the peek.
      stubGateway()
      renderLink()
      await flush()
      const shown = screen.getByRole('link', { name: 'app.ts' })
      act(() => { shown.focus() })
      await flush()
      expect(screen.getByTestId('file-peek-panel')).toBeInTheDocument()
      fireEvent.keyDown(shown, { key: 'Escape' })
      expect(screen.queryByTestId('file-peek-panel')).toBeNull()
      expect(dialog).toHaveBeenCalledTimes(1)
    } finally {
      document.removeEventListener('keydown', dialog)
    }
  })

  it('reads on behalf of the chat the transcript belongs to', async () => {
    const reads = stubGateway()
    renderLink(`${FILE}:20`, vi.fn(), 'chat-7')
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(reads).toHaveLength(1)
    expect(reads[0].searchParams.get('slot')).toBe('chat-7')
    expect(screen.getByTestId('file-peek-panel')).toBeInTheDocument()
  })

  it('reads on behalf of the chat from a subagent or workflow completion card too', async () => {
    // The two cards render their body through the same renderer as the
    // assistant row; a file link in a result must not read without the chat.
    const reads = stubGateway()
    const store = createTestStore({ chat: {} as unknown as RootState['chat'] })
    const subagent = [
      '[Subagent completion event]', 'Agent `53e3e5eb` (kirocrew) completed ✅', 'Task: Fix the thing', '',
      `See [app.ts](${FILE}:20).`,
    ].join('\n')
    renderWithProviders(
      <SubagentCompletionCard message={{ role: 'subagent', content: subagent, cls: '' }} onFileOpen={vi.fn()} peekSlot="chat-7" />,
      { store },
    )
    fireEvent.click(screen.getByText('Show details'))
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(reads).toHaveLength(1)
    expect(reads[0].searchParams.get('slot')).toBe('chat-7')
    cleanup()
    clearPeekCache()

    const workflow = [
      '[Workflow completion event]', 'Workflow `kirocrew-bug-deep-dive` (wf_000001) → **finished**', '',
      'Result:', `See [app.ts](${FILE}:20).`, '', "Use workflow_result('wf_000001') for the full event stream.",
    ].join('\n')
    renderWithProviders(
      <WorkflowCompletionCard message={{ role: 'assistant', content: workflow, cls: '' }} onFileOpen={vi.fn()} peekSlot="chat-7" />,
      { store },
    )
    fireEvent.click(screen.getByText('Show result'))
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(reads).toHaveLength(2)
    expect(reads[1].searchParams.get('slot')).toBe('chat-7')
  })

  it('shows a passive error for a rejected read and asks again on the next hover', async () => {
    const reads = stubGateway({ outcomes: [new TypeError('network unavailable'), 200] })
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })

    rest(link)
    await flush()
    const panel = screen.getByTestId('file-peek-panel')
    const notice = screen.getByTestId('file-peek-error')
    expect(notice).toHaveAttribute('role', 'status')
    expect(notice).toHaveTextContent('Preview failed to load')
    expect(screen.getByTestId('file-peek-title')).toHaveTextContent('app.ts:20')
    expect(screen.getByTestId('file-peek-path')).toHaveTextContent(FILE)
    expect(panel).toHaveTextContent('Click to open')
    expect(panel.querySelector('button')).toBeNull()
    expect(screen.queryByTestId('file-peek-lines')).toBeNull()

    fireEvent.pointerOut(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    rest(link)
    await flush()
    expect(screen.queryByTestId('file-peek-error')).toBeNull()
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('line 20')
    expect(reads).toHaveLength(2)
  })

  it('shows the passive error for a 503 response', async () => {
    stubGateway({ status: 503 })
    renderLink()
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(screen.getByTestId('file-peek-error')).toHaveTextContent('Preview failed to load')
    expect(screen.queryByTestId('file-peek-lines')).toBeNull()
  })

  it('shows the passive error for a throttled read (429) and asks again on the next hover', async () => {
    const reads = stubGateway({ outcomes: [429, 200] })
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })

    rest(link)
    await flush()
    expect(screen.getByTestId('file-peek-error')).toHaveTextContent('Preview failed to load')
    expect(screen.queryByTestId('file-peek-lines')).toBeNull()

    fireEvent.pointerOut(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    rest(link)
    await flush()
    expect(screen.queryByTestId('file-peek-error')).toBeNull()
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('line 20')
    expect(reads).toHaveLength(2)
  })

  it('keeps an aborted read silent and asks again on the next hover', async () => {
    const reads = stubGateway({ outcomes: [new DOMException('aborted', 'AbortError'), 200] })
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })

    rest(link)
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(screen.queryByTestId('file-peek-error')).toBeNull()
    fireEvent.pointerOut(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })

    rest(link)
    await flush()
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('line 20')
    expect(reads).toHaveLength(2)
  })

  it('shows nothing, and asks once, when the gateway refuses the read', async () => {
    const reads = stubGateway({ status: 403 })
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    rest(link)
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(screen.queryByTestId('file-peek-error')).toBeNull()
    fireEvent.pointerOut(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    rest(link)
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(1)
  })

  it('shows nothing for a binary file and for a gateway without the line window', async () => {
    stubGateway({ binary: true })
    const { unmount } = render(<MarkdownRenderer content={`See [logo](/home/me/repo/src/app.ts:1).`} onFileOpen={vi.fn()} slotKey="chat-1" />)
    await flush()
    rest(screen.getByRole('link', { name: 'logo' }))
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    unmount()
    clearPeekCache()

    stubGateway({ headers: false })
    renderLink()
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
  })

  it('gives a file link with no line reference no peek and no read', async () => {
    const reads = stubGateway()
    renderLink(FILE)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(0)
  })

  it('reads nothing until the config says link peeks are on', async () => {
    const reads = stubGateway()
    queryClient.clear()
    renderLink()
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(0)
  })

  it('shows nothing with link peeks switched off, while a web link keeps its address bubble', async () => {
    const reads = stubGateway()
    setLinkPeeks(false)
    render(<MarkdownRenderer content={`Read [app.ts](${FILE}:20) and [the docs](https://example.com/docs).`} onFileOpen={vi.fn()} slotKey="chat-1" />)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(0)

    fireEvent.mouseEnter(screen.getByRole('link', { name: 'the docs' }))
    act(() => { vi.advanceTimersByTime(FILE_PEEK_OPEN_MS) })
    expect(screen.getByRole('tooltip')).toHaveTextContent('https://example.com/docs')
  })

  it('shows nothing while the message is still streaming', async () => {
    const reads = stubGateway()
    // The renderer holds a live tail's links back as plain text, so the gate
    // is exercised through the hook under a streaming block's own context.
    render(
      <LinkUnfurlCtx.Provider value={{ enabled: false, live: true }}>
        <PeekProbe />
      </LinkUnfurlCtx.Provider>,
    )
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(0)
  })

  it('shows a failed deadline, aborts its fetch, and reads again on the next hover', async () => {
    const signals: AbortSignal[] = []
    const reads = stubGateway({ outcomes: ['stall'], signals })
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })

    rest(link)
    await flush()
    expect(reads).toHaveLength(1)
    expect(signals[0].aborted).toBe(false)
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()

    await act(async () => { await vi.advanceTimersByTimeAsync(FILE_PEEK_TIMEOUT_MS) })
    expect(signals[0].aborted).toBe(true)
    expect(screen.getByTestId('file-peek-error')).toHaveTextContent('Preview failed to load')
    expect(screen.getByTestId('file-peek-title')).toHaveTextContent('app.ts:20')

    fireEvent.pointerOut(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    rest(link)
    await flush()
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('line 20')
    expect(reads).toHaveLength(2)
  })

  it('cuts a long line before an emoji that lies across the cap, never inside its surrogate pair', async () => {
    // Line 20 has an emoji lying across the 160-unit cap, line 21 one that
    // ends exactly at it.
    const across = `${'a'.repeat(159)}😀 tail`
    const upTo = `${'b'.repeat(158)}😀 tail`
    stubGateway({ line: n => (n === 20 ? across : n === 21 ? upTo : lineText(n)) })
    renderLink(`${FILE}:20-21`)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    const [cut, kept] = Array.from(screen.getByTestId('file-peek-panel').querySelectorAll('[data-peek-line="ref"]'), el => el.textContent)
    // Half a surrogate pair is not a character: the cut moves back to before it.
    expect(cut).toBe(`20 ${'a'.repeat(159)}…`)
    expect(kept).toBe(`21 ${'b'.repeat(158)}😀…`)
  })
})

describe('where the panel goes', () => {
  const realInnerHeight = window.innerHeight
  const realInnerWidth = window.innerWidth
  /** The link's box in the window; a test moves it and fires a scroll. */
  let box = { top: 0, bottom: 0 }
  let horizontalBox = { left: 40, right: 100 }

  interface PanelMetrics {
    scrollHeight: number
    clientHeight: number
    linesScrollHeight?: number
    linesClientHeight?: number
  }

  /** jsdom lays nothing out, so these tests give the window a height, the
   *  link a box and the panel a height: `natural` when nothing caps it, the
   *  cap when that is lower, as a browser reports a box under `max-height`.
   *  `panelMetrics` distinguishes overflow in the panel itself from overflow
   *  in its independently scrolling lines box. */
  function stubLayout(
    link: HTMLElement,
    viewport: number,
    natural: number,
    panelMetrics: PanelMetrics = { scrollHeight: 0, clientHeight: 0 },
  ) {
    Object.defineProperty(window, 'innerHeight', { configurable: true, writable: true, value: viewport })
    vi.spyOn(link, 'getBoundingClientRect').mockImplementation(() => ({
      ...box,
      ...horizontalBox,
      x: horizontalBox.left,
      y: box.top,
      width: horizontalBox.right - horizontalBox.left,
      height: box.bottom - box.top,
      toJSON: () => ({}),
    }))
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
      if (this.dataset.testid !== 'file-peek-panel') return 0
      const cap = parseFloat(this.style.maxHeight)
      return Number.isNaN(cap) ? natural : Math.min(natural, cap)
    })
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) {
      if (this.dataset.testid === 'file-peek-panel') return panelMetrics.scrollHeight
      if (this.dataset.testid === 'file-peek-lines') return panelMetrics.linesScrollHeight ?? 0
      return 0
    })
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) {
      if (this.dataset.testid === 'file-peek-panel') return panelMetrics.clientHeight
      if (this.dataset.testid === 'file-peek-lines') return panelMetrics.linesClientHeight ?? 0
      return 0
    })
  }
  /** Scroll the transcript so the link sits at `next`. */
  function scrollLinkTo(next: { top: number; bottom: number }) {
    box = next
    fireEvent.scroll(window)
  }

  afterEach(() => {
    vi.restoreAllMocks()
    horizontalBox = { left: 40, right: 100 }
    Object.defineProperty(window, 'innerHeight', { configurable: true, writable: true, value: realInnerHeight })
    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: realInnerWidth })
  })

  it('keeps a table link peek while partly clipped sideways and closes it past the scroller edge', async () => {
    stubGateway()
    render(
      <MarkdownRenderer
        content={`| file |\n| --- |\n| [app.ts](${FILE}:20) |`}
        onFileOpen={vi.fn()}
        slotKey="chat-1"
      />,
    )
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    const scroller = link.closest('.overflow-x-auto')
    expect(scroller).toBeInstanceOf(HTMLElement)
    box = { top: 20, bottom: 38 }
    horizontalBox = { left: -10, right: 20 }
    stubLayout(link, 768, 290)
    vi.spyOn(scroller as HTMLElement, 'getBoundingClientRect').mockReturnValue({
      top: 0,
      bottom: 100,
      left: 0,
      right: 200,
      x: 0,
      y: 0,
      width: 200,
      height: 100,
      toJSON: () => ({}),
    })

    act(() => { link.focus() })
    await flush()
    const panel = screen.getByTestId('file-peek-panel')
    fireEvent.scroll(scroller as HTMLElement)
    expect(screen.getByTestId('file-peek-panel')).toBe(panel)

    // Touching the edge still counts as visible; moving fully past it closes.
    horizontalBox = { left: 200, right: 260 }
    fireEvent.scroll(scroller as HTMLElement)
    expect(screen.getByTestId('file-peek-panel')).toBe(panel)
    horizontalBox = { left: 201, right: 261 }
    fireEvent.scroll(scroller as HTMLElement)
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
  })

  it('closes a focused peek when its link moves past the window edge sideways', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 20, bottom: 38 }
    stubLayout(link, 768, 290)

    act(() => { link.focus() })
    await flush()
    expect(screen.getByTestId('file-peek-panel')).toBeInTheDocument()
    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 30 })
    fireEvent.resize(window)
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
  })

  it('keeps a clipped panel mounted but hidden in a centred 320 x 160 window', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 71, bottom: 89 }
    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 320 })
    stubLayout(link, 160, 100, { scrollHeight: 100, clientHeight: 63 })

    rest(link)
    await flush()
    const panel = screen.getByTestId('file-peek-panel')
    expect(panel).toBeInTheDocument()
    expect(panel.style.visibility).toBe('hidden')
  })

  it('shows the same capped panel when only its lines box overflows', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 71, bottom: 89 }
    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 320 })
    stubLayout(link, 160, 100, {
      scrollHeight: 63,
      clientHeight: 63,
      linesScrollHeight: 120,
      linesClientHeight: 40,
    })

    rest(link)
    await flush()
    const panel = screen.getByTestId('file-peek-panel')
    const lines = screen.getByTestId('file-peek-lines')
    fireEvent.scroll(lines)
    expect(panel.style.visibility).toBe('')
    expect(lines.scrollHeight).toBeGreaterThan(lines.clientHeight)
    expect(lines).toHaveClass('overflow-y-auto')
  })

  it('shows a cramped panel after its link moves to room and hides it again on return', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    const metrics = { scrollHeight: 100, clientHeight: 63 }
    box = { top: 71, bottom: 89 }
    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 320 })
    stubLayout(link, 160, 100, metrics)

    rest(link)
    await flush()
    const panel = screen.getByTestId('file-peek-panel')
    expect(panel.style.visibility).toBe('hidden')

    metrics.clientHeight = 100
    scrollLinkTo({ top: 16, bottom: 34 })
    expect(panel.style.visibility).toBe('')

    metrics.clientHeight = 63
    scrollLinkTo({ top: 71, bottom: 89 })
    expect(panel.style.visibility).toBe('hidden')
  })

  it('passes Escape to a dialog when keyboard focus opens a panel hidden by the clipping guard', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 71, bottom: 89 }
    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 320 })
    stubLayout(link, 160, 100, { scrollHeight: 100, clientHeight: 63 })
    const dialog = vi.fn()
    document.addEventListener('keydown', dialog)
    try {
      act(() => { link.focus() })
      await flush()
      expect(screen.getByTestId('file-peek-panel').style.visibility).toBe('hidden')
      fireEvent.keyDown(link, { key: 'Escape' })
      expect(dialog).toHaveBeenCalledTimes(1)
    } finally {
      document.removeEventListener('keydown', dialog)
    }
  })

  it('hides a failed-read panel when its own box clips', async () => {
    stubGateway({ status: 500 })
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 71, bottom: 89 }
    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 320 })
    stubLayout(link, 160, 100, { scrollHeight: 100, clientHeight: 63 })

    rest(link)
    await flush()
    expect(screen.getByTestId('file-peek-error')).toBeInTheDocument()
    expect(screen.getByTestId('file-peek-panel').style.visibility).toBe('hidden')
  })

  it('clamps a long path and reserves three source rows in a 320px-wide capped panel', async () => {
    const longPath = `/${'nested/'.repeat(99)}file.ts`
    expect(longPath.length).toBeGreaterThanOrEqual(700)
    stubGateway({ path: longPath })
    renderLink(`${longPath}:20`)
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 150, bottom: 168 }
    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 320 })
    stubLayout(link, 400, 290)

    rest(link)
    await flush()
    const path = screen.getByTestId('file-peek-path')
    expect(path).toHaveClass('line-clamp-2')
    expect(path).toHaveAttribute('title', longPath)
    expect(path.parentElement).toHaveClass('shrink-0')
    expect(screen.getByTestId('file-peek-title').parentElement).toHaveClass('shrink-0')
    expect(screen.getByTestId('file-peek-lines').style.minHeight).toBe('60px')
  })

  it('keeps a cited line that wraps past a 320px-wide capped box reachable', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 150, bottom: 168 }
    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 320 })
    stubLayout(link, 400, 290)
    // The 60px box holds fewer display rows than this 64px cited line. Its
    // unscrolled top is 80px into the box, so the first fit stops there.
    stubLines({ top: 100, bottom: 160 }, () => 244, 64)

    rest(link)
    await flush()
    const lines = screen.getByTestId('file-peek-lines')
    expect(lines).toHaveClass('overflow-x-hidden', 'overflow-y-auto', 'overscroll-contain')
    expect(lines).not.toHaveClass('overflow-hidden')
    expect(lines.scrollTop).toBe(80)
  })

  it('reserves only the two source rows a short file has', async () => {
    stubGateway({ total: 2 })
    renderLink(`${FILE}:2`)
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 150, bottom: 168 }
    Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 320 })
    stubLayout(link, 400, 290)

    rest(link)
    await flush()
    expect(screen.getByTestId('file-peek-lines').style.minHeight).toBe('44px')
  })

  it('fades the lines bottom only while source rows sit below the fold', async () => {
    stubGateway()
    renderLink()
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    const lines = screen.getByTestId('file-peek-lines')
    Object.defineProperty(lines, 'clientHeight', { configurable: true, value: 60 })
    Object.defineProperty(lines, 'scrollHeight', { configurable: true, value: 120 })
    fireEvent.scroll(lines)
    for (const className of MORE_BELOW_MASK.split(' ')) expect(lines).toHaveClass(className)

    Object.defineProperty(lines, 'scrollHeight', { configurable: true, value: 60 })
    fireEvent.scroll(lines)
    for (const className of MORE_BELOW_MASK.split(' ')) expect(lines).not.toHaveClass(className)
  })

  it('sits above its link when the whole panel fits only there, and under it again once it fits there', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    // 198px are left under the link: more than the 160 a fixed threshold
    // would accept, less than the 290 this panel needs. Above there are 528.
    box = { top: 540, bottom: 558 }
    stubLayout(link, 768, 290)
    rest(link)
    await flush()
    const panel = screen.getByTestId('file-peek-panel')
    expect(panel.style.top).toBe('')
    expect(panel.style.bottom).toBe(`${768 - 540 + 4}px`)
    expect(panel.style.maxHeight).toBe('528px')

    scrollLinkTo({ top: 100, bottom: 118 })
    expect(panel.style.top).toBe('122px')
    expect(panel.style.bottom).toBe('')
  })

  it('measures the panel again when a stale window comes back with as many lines that need more room', async () => {
    let version = 'old'
    let release = () => {}
    const secondRead = new Promise<void>(resolve => { release = resolve })
    const reads = stubGateway({
      line: n => `${version} line ${n}`,
      readGate: read => read === 2 ? secondRead : Promise.resolve(),
    })
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    // 198px are left under the link and 528 above it. The old text needs 150,
    // which fits under the link; the new text wraps to 290, which fits only above.
    box = { top: 540, bottom: 558 }
    stubLayout(link, 768, 150)
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
      if (this.dataset.testid !== 'file-peek-panel') return 0
      const natural = this.textContent?.includes('new line') ? 290 : 150
      const cap = parseFloat(this.style.maxHeight)
      return Number.isNaN(cap) ? natural : Math.min(natural, cap)
    })
    rest(link)
    await flush()
    expect(screen.getByTestId('file-peek-panel').style.top).toBe('562px')
    fireEvent.pointerOut(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()

    // Past the stale time the next hover shows the cached lines at once and
    // reads again behind them.
    act(() => { vi.advanceTimersByTime(FILE_PEEK_STALE_MS + 1) })
    version = 'new'
    rest(link)
    await flush()
    expect(reads).toHaveLength(2)
    const panel = screen.getByTestId('file-peek-panel')
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('old line 20')
    expect(panel.style.top).toBe('562px')

    // The same twelve lines come back with other text: the panel is measured
    // again and moves to the side that holds it.
    await act(async () => { release() })
    await flush()
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('new line 20')
    expect(screen.getByTestId('file-peek-lines').children).toHaveLength(FILE_PEEK_LINES)
    expect(panel.style.top).toBe('')
    expect(panel.style.bottom).toBe(`${768 - 540 + 4}px`)
  })

  it('takes the roomier side, capped to the room there, in a window too short for the panel on either', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    // 220px under the link, 138 above: the 290px panel fits neither.
    box = { top: 150, bottom: 168 }
    stubLayout(link, 400, 290)
    rest(link)
    await flush()
    const panel = screen.getByTestId('file-peek-panel')
    expect(panel.style.top).toBe('172px')
    expect(panel.style.bottom).toBe('')
    expect(panel.style.maxHeight).toBe('220px')

    // The link moves down: 120px under it, 238 above, so the panel moves
    // above it and is capped to that room.
    scrollLinkTo({ top: 250, bottom: 268 })
    expect(panel.style.top).toBe('')
    expect(panel.style.bottom).toBe(`${400 - 250 + 4}px`)
    expect(panel.style.maxHeight).toBe('238px')
  })

  /** Give the lines box and its cited rows boxes, as `stubLayout` gives the
   *  link one: the box spans `frame`, the first cited row ends at
   *  `firstBottom` with the box unscrolled, each row is `rowHeight` px, and a
   *  row moves up by what the box is scrolled, as a browser reports it. */
  function stubLines(frame: { top: number; bottom: number }, firstBottom: () => number, rowHeight = 16) {
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
      const rect = (top: number, bottom: number) => ({ top, bottom, left: 0, right: 0, x: 0, y: top, width: 0, height: bottom - top, toJSON: () => ({}) })
      if (this.matches('[data-testid="file-peek-lines"]')) return rect(frame.top, frame.bottom)
      const lines = this.closest('[data-testid="file-peek-lines"]')
      if (!lines || !this.matches('[data-peek-line="ref"]')) return rect(0, 0)
      const row = Array.from(lines.querySelectorAll('[data-peek-line="ref"]')).indexOf(this)
      const bottom = firstBottom() + rowHeight * row - lines.scrollTop
      return rect(bottom - rowHeight, bottom)
    })
  }

  it('ends a capped panel on the cited line when the cap would cut it, and leaves the lines where they are otherwise', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 150, bottom: 168 }
    stubLayout(link, 400, 290)
    // The lines box ends at 240; the cited line's box ends 22px below that,
    // and another 20px keeps the row clear of the bottom fade.
    let citedBottom = 262
    stubLines({ top: 100, bottom: 240 }, () => citedBottom)
    rest(link)
    await flush()
    const lines = screen.getByTestId('file-peek-lines')
    expect(lines.scrollTop).toBe(42)

    // Placed again with nothing moved, the lines are not written again: a
    // scripted scroll fires a scroll event, and this one would be for nothing.
    const scrollTop = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop')
    let writes = 0
    Object.defineProperty(lines, 'scrollTop', {
      configurable: true,
      get() { return scrollTop?.get?.call(this) },
      set(value: number) { writes += 1; scrollTop?.set?.call(this, value) },
    })
    scrollLinkTo({ top: 150, bottom: 168 })
    expect(writes).toBe(0)
    expect(lines.scrollTop).toBe(42)

    // The cited line fits above the fade zone again: the lines return to the top.
    citedBottom = 210
    scrollLinkTo({ top: 150, bottom: 168 })
    expect(lines.scrollTop).toBe(0)
  })

  it('refits cited lines after a grown box clamps its scroll to the new end', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 150, bottom: 168 }
    const metrics = {
      scrollHeight: 0,
      clientHeight: 0,
      linesScrollHeight: 240,
      linesClientHeight: 140,
    }
    stubLayout(link, 400, 290, metrics)
    const frame = { top: 100, bottom: 240 }
    stubLines(frame, () => 288)
    rest(link)
    await flush()
    const lines = screen.getByTestId('file-peek-lines')
    expect(lines.scrollTop).toBe(68)

    // The browser clamps 68 to the grown box's new 60px scroll end.
    metrics.linesClientHeight = 180
    frame.bottom = 280
    lines.scrollTop = 60
    scrollLinkTo({ top: 150, bottom: 168 })
    expect(lines.scrollTop).toBe(28)

    metrics.linesClientHeight = 140
    frame.bottom = 240
    scrollLinkTo({ top: 150, bottom: 168 })
    expect(lines.scrollTop).toBe(68)
  })

  it('keeps a reader scroll below the fit when it is not at the box end', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 150, bottom: 168 }
    stubLayout(link, 400, 290, {
      scrollHeight: 0,
      clientHeight: 0,
      linesScrollHeight: 240,
      linesClientHeight: 140,
    })
    stubLines({ top: 100, bottom: 240 }, () => 288)
    rest(link)
    await flush()
    const lines = screen.getByTestId('file-peek-lines')
    expect(lines.scrollTop).toBe(68)

    lines.scrollTop = 40
    fireEvent.scroll(lines)
    scrollLinkTo({ top: 152, bottom: 170 })
    expect(lines.scrollTop).toBe(40)
  })

  it('keeps the reader\'s lines scroll when the link moves or the window scrolls', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 150, bottom: 168 }
    stubLayout(link, 400, 290)
    stubLines({ top: 100, bottom: 240 }, () => 262)
    rest(link)
    await flush()
    const lines = screen.getByTestId('file-peek-lines')
    expect(lines.scrollTop).toBe(42)

    // A wheel scroll moves the reader away from the fitted position.
    lines.scrollTop = 90
    fireEvent.scroll(lines)
    fireEvent.scroll(window)
    expect(lines.scrollTop).toBe(90)
    scrollLinkTo({ top: 152, bottom: 170 })
    expect(lines.scrollTop).toBe(90)
  })

  it('shows the whole cited range when it fits the capped lines, and starts at its first line when it does not', async () => {
    stubGateway()
    renderLink(`${FILE}:20-22`)
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 150, bottom: 168 }
    stubLayout(link, 400, 290)
    // Three cited rows end at 262, 278 and 294; the lines box ends at 240 and
    // is 140px tall, so scrolling 74px shows all three above the 20px fade.
    const frame = { top: 100, bottom: 240 }
    stubLines(frame, () => 262)
    rest(link)
    await flush()
    const lines = screen.getByTestId('file-peek-lines')
    expect(lines.scrollTop).toBe(74)

    // A box at the 60px source floor cannot hold the 48px range plus its
    // 20px fade: ending on its last row would scroll the first one away, so
    // the lines stop with the first row, which starts 146px down, at the top.
    frame.bottom = 160
    scrollLinkTo({ top: 150, bottom: 168 })
    expect(lines.scrollTop).toBe(146)
  })

  it('does not place the panel again for a scroll inside it', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 150, bottom: 168 }
    stubLayout(link, 400, 290)
    rest(link)
    await flush()
    const reads = () => vi.mocked(link.getBoundingClientRect).mock.calls.length
    const before = reads()
    // The capped panel scrolls its own lines, and that scroll reaches the
    // window's capture listener like any other.
    fireEvent.scroll(screen.getByTestId('file-peek-lines'))
    expect(reads()).toBe(before)
    // A scroll anywhere else may have moved the link, so its box is read again.
    fireEvent.scroll(window)
    expect(reads()).toBeGreaterThan(before)
  })
})

describe('the chat a peek reads for, per host', () => {
  const TS = '2026-12-10T00:00:00Z'
  const BLOCKED_HOST = 'reviews.corp.example'
  const BLOCKED = { url: `https://${BLOCKED_HOST}/reviews?filter=abc`, domain: BLOCKED_HOST, rule: 'exfil_query_length', query_chars: 290, withheld: null }
  const REPLY = { role: 'assistant', content: `See [app.ts](${FILE}:20).`, cls: '', ts: TS } as ChatMessage
  const SUBAGENT = {
    role: 'subagent',
    cls: '',
    ts: TS,
    content: [
      '[Subagent completion event]', 'Agent `53e3e5eb` (kirocrew) completed ✅', 'Task: Fix the thing', '',
      `See [app.ts](${FILE}:20) and [the review](${BLOCKED.url}).`,
    ].join('\n'),
    meta: { link_blocks: [BLOCKED] },
  } as ChatMessage
  const WORKFLOW = {
    role: 'assistant',
    cls: '',
    ts: TS,
    content: [
      '[Workflow completion event]', 'Workflow `kirocrew-bug-deep-dive` (wf_000001) → **finished**', '',
      'Result:', `See [app.ts](${FILE}:20).`, '', "Use workflow_result('wf_000001') for the full event stream.",
    ].join('\n'),
  } as ChatMessage
  /** The crew window's registry: another gateway's session, whose peer key
   *  matches a chat on this one. */
  const crewWindow = () => createCrewWindowRenderers({
    instanceId: 'peer-1', name: 'Peer', key: 'chat-7',
    canRewind: () => false, onRewind: () => false, regenerateRow: null, onRegenerate: () => undefined,
  })

  /** Draw `m` through a host's registry, with the file opener the host's
   *  transcript list puts on the row context. */
  function renderRow(m: ChatMessage, renderers: readonly MessageRenderer[], onFileOpen?: MessageRenderContext['onFileOpen']) {
    const entry = resolveRenderer(m, mergeRenderers(renderers))
    if (!entry) throw new Error(`no renderer for ${m.role}`)
    const ctx: MessageRenderContext = {
      index: 0, messages: [m], running: false, key: 'k0', hideCardOwnedOAuth: false,
      autoDeniedIds: new Set<string>(), onFileOpen, wrapper: c => c, row: c => c,
    }
    return renderWithProviders(<>{entry.render(m, ctx)}</>, { store: createTestStore({ chat: {} as unknown as RootState['chat'] }) })
  }
  /** Every URL the page fetched. */
  const fetched = () => vi.mocked(globalThis.fetch).mock.calls.map(([url]) => new URL(String(url), 'http://dashboard.test'))

  it('reads for the chat from a reply drawn as a split-view pane draws it, with its reveal slot and no slotKey', async () => {
    const reads = stubGateway()
    const onFileOpen = vi.fn()
    renderRow(REPLY, createTranscriptRenderers({ slot: 'chat-7', revealSlot: 'chat-7', onFileOpen }), onFileOpen)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(reads.map(u => u.searchParams.get('slot'))).toEqual(['chat-7'])
    expect(screen.getByTestId('file-peek-panel')).toBeInTheDocument()
  })

  it('starts no read in a relayed pane while the same link peeks locally', async () => {
    const reads = stubGateway()
    vi.mocked(isRelayedPane).mockReturnValue(true)
    renderLink()
    await flush()
    const relayed = screen.getByRole('link', { name: 'app.ts' })
    rest(relayed)
    act(() => { relayed.focus() })
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(0)

    cleanup()
    clearPeekCache()
    vi.mocked(isRelayedPane).mockReturnValue(false)
    renderLink()
    await flush()
    const local = screen.getByRole('link', { name: 'app.ts' })
    rest(local)
    act(() => { local.focus() })
    await flush()
    expect(screen.getByTestId('file-peek-panel')).toBeInTheDocument()
    expect(reads).toHaveLength(1)
  })

  it.each<[string, TranscriptRendererOptions]>([
    ['the chat page', { slot: 'chat-7' }],
    ['a split-view pane', { slot: 'chat-7', revealSlot: 'chat-7' }],
  ])('reads for the chat from both completion cards on %s, and leaves their Blocked link card without Allow', async (_host, opts) => {
    const reads = stubGateway()
    const renderers = createTranscriptRenderers({ ...opts, onFileOpen: vi.fn() })
    renderRow(SUBAGENT, renderers)
    fireEvent.click(screen.getByText('Show details'))
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(reads.map(u => u.searchParams.get('slot'))).toEqual(['chat-7'])
    // The chat reaches the peek alone: the card's redaction records still
    // have no local slot, so its Blocked link card offers no Allow.
    fireEvent.click(screen.getByTestId('blocked-link-inspect'))
    expect(screen.getByTestId('blocked-link-card')).toBeInTheDocument()
    expect(screen.queryByTestId('blocked-link-allow')).toBeNull()
    cleanup()
    clearPeekCache()

    renderRow(WORKFLOW, renderers)
    fireEvent.click(screen.getByText('Show result'))
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(reads.map(u => u.searchParams.get('slot'))).toEqual(['chat-7', 'chat-7'])
  })

  it("offers no Allow on another gateway's completion card in the crew window, and reads no file for it", async () => {
    stubGateway()
    renderRow(SUBAGENT, crewWindow())
    fireEvent.click(screen.getByText('Show details'))
    await flush()
    fireEvent.click(screen.getByTestId('blocked-link-inspect'))
    expect(screen.getByTestId('blocked-link-card')).toBeInTheDocument()
    expect(screen.queryByTestId('blocked-link-allow')).toBeNull()
    // The window opens none of this gateway's files from its rows, so the link
    // is never probed and never peeks, and nothing names the peer's session.
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(fetched().filter(u => u.pathname === '/api/file-read')).toEqual([])
    expect(fetched().filter(u => u.searchParams.has('slot'))).toEqual([])
  })

  it('gives a completion card no peek when its host opens no file from it, whatever slot the host names', async () => {
    // A folder opener alone lets the probe run and confirms the link, but the
    // card is handed no chat to read for, so the link gets no peek and no read.
    const reads = stubGateway()
    renderRow(SUBAGENT, createTranscriptRenderers({ slot: crewWindowSlot('peer-1', 'chat-7'), onFolderOpen: vi.fn() }))
    fireEvent.click(screen.getByText('Show details'))
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(0)
  })

  it('gives a link no peek and no read when its host names no chat', async () => {
    // A read that names no chat is one the remote-chat guard cannot refuse, so
    // a renderer mounted outside a chat (a file preview, an embed) never peeks.
    const reads = stubGateway()
    renderLink(`${FILE}:20`, vi.fn(), null)
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(0)
  })
})
