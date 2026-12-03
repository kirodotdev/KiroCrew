/**
 * The hover peek on a chat link to a local file (`markdown/filePeek.tsx`):
 * behind the `link_peeks` feature preview, a link the probe confirmed as a
 * file, carrying a line reference, shows the lines around that line once the
 * pointer rests on it or keyboard focus lands on it. The read is the gateway's
 * own `/api/file-read` with the line window from #40480, asked for the lines
 * shown and no more; an intentional refusal leaves the link as it is, while a
 * failed read shows a passive notice inside the panel.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { LinkUnfurlCtx } from '../components/markdown/contexts'
import { FILE_PEEK_CLOSE_MS, FILE_PEEK_OPEN_MS, useFilePeek } from '../components/markdown/filePeek'
import {
  __filePeekInFlight, fetchFilePeek, FilePeekBusy, FILE_PEEK_LINES, FILE_PEEK_MAX_IN_FLIGHT, FILE_PEEK_TIMEOUT_MS,
  filePeekQueryKey, filePeekWindow,
} from '../components/markdown/filePeekRead'
import { queryClient } from '../api/queryClient'
import { cachePreviewFlag, PREVIEW_LINK_PEEKS } from '../utils/previewFlags'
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
function stubGateway({ status = 200, headers = true, binary = false, cutAfter, total = TOTAL, outcomes, line = lineText }: {
  status?: number
  headers?: boolean
  binary?: boolean
  /** The gateway's window cap stops the body after this many lines (`X-Window-Truncated`). */
  cutAfter?: number
  /** Number of lines in the stubbed file. */
  total?: number
  /** Per-read status, transport failure, or a request that never answers, consumed in order. */
  outcomes?: Array<number | Error | 'stall'>
  /** The text of line `n` of the stubbed file. */
  line?: (n: number) => string
} = {}) {
  const reads: URL[] = []
  globalThis.fetch = vi.fn((url: unknown, init?: RequestInit) => {
    if (isKindsRequest(url, init)) return Promise.resolve(kindsResponse(kindsRequestPaths(init), p => (p === FILE ? 'file' : null)))
    const u = new URL(String(url), 'http://dashboard.test')
    if (u.pathname !== '/api/file-read') return Promise.resolve(new Response('', { status: 404 }))
    reads.push(u)
    const outcome = outcomes?.shift()
    if (outcome === 'stall') return stalled(init)
    if (outcome instanceof Error) return Promise.reject(outcome)
    if (binary) return Promise.resolve(new Response('', { status: 200, headers: { 'X-File-Binary': 'true' } }))
    const start = Number(u.searchParams.get('start') ?? 1)
    const wanted = Math.min(total, Number(u.searchParams.get('end') ?? total))
    const end = cutAfter != null ? Math.min(wanted, start + cutAfter - 1) : wanted
    const body = Array.from({ length: end - start + 1 }, (_, i) => line(start + i)).join('\n') + '\n'
    const h: Record<string, string> = headers ? { 'X-Line-Start': String(start), 'X-Line-End': String(end), 'X-Line-Total': String(total) } : {}
    if (end < wanted) h['X-Window-Truncated'] = 'true'
    // A refusal carries no body or window headers on the real gateway; the
    // status test sends a whole valid window with them, so the status alone
    // is what refuses the card.
    return Promise.resolve(new Response(body, { status: outcome ?? status, headers: h }))
  }) as unknown as typeof fetch
  return reads
}

/** Rest the mouse on `el` for the peek's pause. */
function rest(el: Element, ms = FILE_PEEK_OPEN_MS) {
  fireEvent.pointerOver(el, mouse)
  act(() => { vi.advanceTimersByTime(ms) })
}
/** Let the probe batch, the read and react-query's notifier (all on timers)
 *  settle; far shorter than the peek's own pause. */
const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(20) })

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
  vi.useFakeTimers()
  cachePreviewFlag(PREVIEW_LINK_PEEKS, true)
})
afterEach(() => {
  // Unmount first: turning the preview off fires its change event into a mounted link.
  cleanup()
  globalThis.fetch = realFetch
  __resetPathKindCache()
  queryClient.clear()
  cachePreviewFlag(PREVIEW_LINK_PEEKS, false)
  vi.useRealTimers()
})

describe('filePeekWindow', () => {
  it('puts the referenced line a third of the way down and starts at 1 near the top', () => {
    expect(filePeekWindow(20)).toEqual({ start: 16, end: 27 })
    expect(filePeekWindow(2)).toEqual({ start: 1, end: FILE_PEEK_LINES })
    expect(filePeekWindow(1)).toEqual({ start: 1, end: FILE_PEEK_LINES })
  })
})

describe('the read', () => {
  it('refuses a read past the in-flight bound before any request, and frees the bound when reads settle', async () => {
    const pending: Array<(r: Response) => void> = []
    const fetchMock = vi.fn(() => new Promise<Response>(resolve => { pending.push(resolve) }))
    globalThis.fetch = fetchMock as unknown as typeof fetch
    const range = filePeekWindow(20)
    const first = Array.from({ length: FILE_PEEK_MAX_IN_FLIGHT }, (_, i) => fetchFilePeek(`${FILE}${i}`, range))
    expect(__filePeekInFlight()).toBe(FILE_PEEK_MAX_IN_FLIGHT)
    await expect(fetchFilePeek(`${FILE}-one-more`, range)).rejects.toBeInstanceOf(FilePeekBusy)
    expect(fetchMock).toHaveBeenCalledTimes(FILE_PEEK_MAX_IN_FLIGHT)
    for (const resolve of pending) resolve(new Response('a\nb\n', { status: 200, headers: { 'X-Line-Start': '16' } }))
    await Promise.all(first)
    expect(__filePeekInFlight()).toBe(0)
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

  it('refuses a truncated window but returns a complete short window independently of its citation', async () => {
    // The cap stopped the body short and the gateway said so.
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response('line 16\nline 17\n', {
      status: 200, headers: { 'X-Line-Start': '16', 'X-Line-End': '17', 'X-Window-Truncated': 'true' },
    }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20))).toEqual({ ok: false, lines: [], start: 0 })
    // A short file is still a valid cached window. The link that requested it
    // decides separately whether its citation is one of these lines.
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response('line 16\nline 17\nline 18\n', {
      status: 200, headers: { 'X-Line-Start': '16', 'X-Line-End': '18' },
    }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20))).toMatchObject({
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

  it('gives up a read that never answers at its deadline, headers or body, and frees its place', async () => {
    // Headers that never arrive.
    globalThis.fetch = vi.fn((_url: unknown, init?: RequestInit) => stalled(init)) as unknown as typeof fetch
    const noHeaders = expect(fetchFilePeek(FILE, filePeekWindow(20))).rejects.toMatchObject({ name: 'TimeoutError' })
    await vi.advanceTimersByTimeAsync(FILE_PEEK_TIMEOUT_MS - 1)
    expect(__filePeekInFlight()).toBe(1)
    await vi.advanceTimersByTimeAsync(1)
    await noHeaders
    expect(__filePeekInFlight()).toBe(0)

    // Headers that arrive, then a body that never does: the same deadline.
    globalThis.fetch = vi.fn((_url: unknown, init?: RequestInit) => Promise.resolve({
      status: 200, ok: true, headers: new Headers({ 'X-Line-Start': '16' }), text: () => stalled(init),
    })) as unknown as typeof fetch
    const noBody = expect(fetchFilePeek(FILE, filePeekWindow(20))).rejects.toMatchObject({ name: 'TimeoutError' })
    await vi.advanceTimersByTimeAsync(FILE_PEEK_TIMEOUT_MS - 1)
    expect(__filePeekInFlight()).toBe(1)
    await vi.advanceTimersByTimeAsync(1)
    await noBody
    expect(__filePeekInFlight()).toBe(0)
  })

  it('ends a read its caller aborts as an abort, not as a timeout', async () => {
    globalThis.fetch = vi.fn((_url: unknown, init?: RequestInit) => stalled(init)) as unknown as typeof fetch
    const caller = new AbortController()
    const read = expect(fetchFilePeek(FILE, filePeekWindow(20), caller.signal)).rejects.toMatchObject({ name: 'AbortError' })
    caller.abort()
    await read
    expect(__filePeekInFlight()).toBe(0)
  })
})

describe('file peek in a message', () => {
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
    queryClient.clear()
    await exercise('line 1')
  })

  it('shows nothing when the window cap stopped the body before the referenced line', async () => {
    const reads = stubGateway({ cutAfter: 3 })
    renderLink()
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(reads).toHaveLength(1)
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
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
      queryClient.clear()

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
    queryClient.clear()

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

  it('keeps an in-flight-bound refusal silent', async () => {
    const pending: Array<(response: Response) => void> = []
    const reads: URL[] = []
    globalThis.fetch = vi.fn((url: unknown, init?: RequestInit) => {
      if (isKindsRequest(url, init)) {
        return Promise.resolve(kindsResponse(kindsRequestPaths(init), p => (p === FILE ? 'file' : null)))
      }
      reads.push(new URL(String(url), 'http://dashboard.test'))
      return new Promise<Response>(resolve => { pending.push(resolve) })
    }) as unknown as typeof fetch
    const range = filePeekWindow(20)
    const held = Array.from(
      { length: FILE_PEEK_MAX_IN_FLIGHT },
      (_, i) => fetchFilePeek(`${FILE}-held-${i}`, range),
    )

    try {
      renderLink()
      await flush()
      rest(screen.getByRole('link', { name: 'app.ts' }))
      await flush()
      expect(screen.queryByTestId('file-peek-panel')).toBeNull()
      expect(screen.queryByTestId('file-peek-error')).toBeNull()
      expect(reads).toHaveLength(FILE_PEEK_MAX_IN_FLIGHT)
    } finally {
      // Release the direct reads even when an assertion fails, so the module's
      // in-flight bound cannot poison a later test in this file.
      for (const resolve of pending) resolve(new Response('', { status: 403 }))
      await Promise.all(held)
    }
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
    queryClient.clear()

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

  it('shows nothing with the preview flag off, while a web link keeps its address bubble', async () => {
    const reads = stubGateway()
    cachePreviewFlag(PREVIEW_LINK_PEEKS, false)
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

  it('shows the failure notice for a read that outlasts its deadline, and frees its place for the next peek', async () => {
    // Three links whose windows differ, so each is its own read; the first
    // two reads never answer.
    const reads = stubGateway({ outcomes: ['stall', 'stall'] })
    render(<MarkdownRenderer content={`See [top](${FILE}:1), [middle](${FILE}:20) and [end](${FILE}:39).`} onFileOpen={vi.fn()} slotKey="chat-1" />)
    await flush()
    const [top, middle, end] = ['top', 'middle', 'end'].map(name => screen.getByRole('link', { name }))

    rest(top)
    await flush()
    fireEvent.pointerOut(top, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    rest(middle)
    await flush()
    // Both places are held, and a pending read draws nothing.
    expect(reads).toHaveLength(FILE_PEEK_MAX_IN_FLIGHT)
    expect(__filePeekInFlight()).toBe(FILE_PEEK_MAX_IN_FLIGHT)
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()

    // At the deadline the link still under the pointer says the read failed,
    // and both places are free again.
    await act(async () => { await vi.advanceTimersByTimeAsync(FILE_PEEK_TIMEOUT_MS) })
    expect(__filePeekInFlight()).toBe(0)
    expect(screen.getByTestId('file-peek-error')).toHaveTextContent('Preview failed to load')
    expect(screen.getByTestId('file-peek-title')).toHaveTextContent('app.ts:20')

    // So the next link reads: without the deadline it would be refused as
    // busy for as long as the two requests hung, and show nothing.
    fireEvent.pointerOut(middle, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    rest(end)
    await flush()
    expect(screen.getByTestId('file-peek-lines')).toHaveTextContent('line 39')
    expect(reads).toHaveLength(FILE_PEEK_MAX_IN_FLIGHT + 1)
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
  /** The link's box in the window; a test moves it and fires a scroll. */
  let box = { top: 0, bottom: 0 }

  /** jsdom lays nothing out, so these tests give the window a height, the
   *  link a box and the panel a height: `natural` when nothing caps it, the
   *  cap when that is lower, as a browser reports a box under `max-height`. */
  function stubLayout(link: HTMLElement, viewport: number, natural: number) {
    Object.defineProperty(window, 'innerHeight', { configurable: true, writable: true, value: viewport })
    vi.spyOn(link, 'getBoundingClientRect').mockImplementation(() => ({
      ...box, left: 40, right: 100, x: 40, y: box.top, width: 60, height: box.bottom - box.top, toJSON: () => ({}),
    }))
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
      if (this.dataset.testid !== 'file-peek-panel') return 0
      const cap = parseFloat(this.style.maxHeight)
      return Number.isNaN(cap) ? natural : Math.min(natural, cap)
    })
  }
  /** Scroll the transcript so the link sits at `next`. */
  function scrollLinkTo(next: { top: number; bottom: number }) {
    box = next
    fireEvent.scroll(window)
  }

  afterEach(() => {
    vi.restoreAllMocks()
    Object.defineProperty(window, 'innerHeight', { configurable: true, writable: true, value: realInnerHeight })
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
   *  `firstBottom` with the box unscrolled, each row is 16px, and a row moves
   *  up by what the box is scrolled, as a browser reports it. */
  function stubLines(frame: { top: number; bottom: number }, firstBottom: () => number) {
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
      const rect = (top: number, bottom: number) => ({ top, bottom, left: 0, right: 0, x: 0, y: top, width: 0, height: bottom - top, toJSON: () => ({}) })
      if (this.matches('[data-testid="file-peek-lines"]')) return rect(frame.top, frame.bottom)
      const lines = this.closest('[data-testid="file-peek-lines"]')
      if (!lines || !this.matches('[data-peek-line="ref"]')) return rect(0, 0)
      const row = Array.from(lines.querySelectorAll('[data-peek-line="ref"]')).indexOf(this)
      const bottom = firstBottom() + 16 * row - lines.scrollTop
      return rect(bottom - 16, bottom)
    })
  }

  it('ends a capped panel on the cited line when the cap would cut it, and leaves the lines where they are otherwise', async () => {
    stubGateway()
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 150, bottom: 168 }
    stubLayout(link, 400, 290)
    // The lines box ends at 240; the cited line's box ends 22px below that.
    let citedBottom = 262
    stubLines({ top: 100, bottom: 240 }, () => citedBottom)
    rest(link)
    await flush()
    const lines = screen.getByTestId('file-peek-lines')
    expect(lines.scrollTop).toBe(22)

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
    expect(lines.scrollTop).toBe(22)

    // The cited line fits again: the lines go back to their first one.
    citedBottom = 230
    scrollLinkTo({ top: 150, bottom: 168 })
    expect(lines.scrollTop).toBe(0)
  })

  it('shows the whole cited range when it fits the capped lines, and starts at its first line when it does not', async () => {
    stubGateway()
    renderLink(`${FILE}:20-22`)
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    box = { top: 150, bottom: 168 }
    stubLayout(link, 400, 290)
    // Three cited rows end at 262, 278 and 294; the lines box ends at 240 and
    // is 140px tall, so scrolling 54px shows all three.
    const frame = { top: 100, bottom: 240 }
    stubLines(frame, () => 262)
    rest(link)
    await flush()
    const lines = screen.getByTestId('file-peek-lines')
    expect(lines.scrollTop).toBe(54)

    // A box 30px tall cannot hold the range: ending on its last row would
    // scroll the first one away, so the lines stop with the first row, which
    // starts 146px down, at the top.
    frame.bottom = 130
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
    queryClient.clear()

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
