/**
 * The hover peek on a chat link to a local file (`markdown/filePeek.tsx`):
 * behind the `link_peeks` feature preview, a link the probe confirmed as a
 * file, carrying a line reference, shows the lines around that line once the
 * pointer rests on it or keyboard focus lands on it. The read is the gateway's
 * own `/api/file-read` with the line window from #40480, asked for the lines
 * shown and no more; anything the gateway refuses leaves the link as it is.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { LinkUnfurlCtx } from '../components/markdown/contexts'
import { FILE_PEEK_CLOSE_MS, FILE_PEEK_OPEN_MS, useFilePeek } from '../components/markdown/filePeek'
import {
  __filePeekInFlight, fetchFilePeek, FilePeekBusy, FILE_PEEK_LINES, FILE_PEEK_MAX_IN_FLIGHT, filePeekQueryKey, filePeekWindow,
} from '../components/markdown/filePeekRead'
import { queryClient } from '../api/queryClient'
import { cachePreviewFlag, PREVIEW_LINK_PEEKS } from '../utils/previewFlags'
import { __resetPathKindCache } from '../hooks/usePathKind'
import SubagentCompletionCard from '../pages/chat/SubagentCompletionCard'
import WorkflowCompletionCard from '../pages/chat/WorkflowCompletionCard'
import type { RootState } from '../store'
import { createTestStore, renderWithProviders } from './helpers'
import { isKindsRequest, kindsRequestPaths, kindsResponse } from './pathKindStub'

const FILE = '/home/me/repo/src/app.ts'
const TOTAL = 40
/** Line `n` of the stubbed file: markdown and HTML in it must render as text. */
const lineText = (n: number) => `line ${n} **not bold** <b>not html</b>`

const mouse = { pointerType: 'mouse' }
const realFetch = globalThis.fetch

/** The gateway as the peek sees it: the probe confirms FILE, and file-read
 *  answers the window it was asked for (status and headers per `answer`). */
function stubGateway({ status = 200, headers = true, binary = false, cutAfter }: {
  status?: number
  headers?: boolean
  binary?: boolean
  /** The gateway's window cap stops the body after this many lines (`X-Window-Truncated`). */
  cutAfter?: number
} = {}) {
  const reads: URL[] = []
  globalThis.fetch = vi.fn((url: unknown, init?: RequestInit) => {
    if (isKindsRequest(url, init)) return Promise.resolve(kindsResponse(kindsRequestPaths(init), p => (p === FILE ? 'file' : null)))
    const u = new URL(String(url), 'http://dashboard.test')
    if (u.pathname !== '/api/file-read') return Promise.resolve(new Response('', { status: 404 }))
    reads.push(u)
    if (binary) return Promise.resolve(new Response('', { status: 200, headers: { 'X-File-Binary': 'true' } }))
    const start = Number(u.searchParams.get('start') ?? 1)
    const wanted = Math.min(TOTAL, Number(u.searchParams.get('end') ?? TOTAL))
    const end = cutAfter != null ? Math.min(wanted, start + cutAfter - 1) : wanted
    const body = Array.from({ length: end - start + 1 }, (_, i) => lineText(start + i)).join('\n') + '\n'
    const h: Record<string, string> = headers ? { 'X-Line-Start': String(start), 'X-Line-End': String(end), 'X-Line-Total': String(TOTAL) } : {}
    if (end < wanted) h['X-Window-Truncated'] = 'true'
    // A refusal carries no body or window headers on the real gateway; the
    // status test sends a whole valid window with them, so the status alone
    // is what refuses the card.
    return Promise.resolve(new Response(body, { status, headers: h }))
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
 *  `slotKey` is the chat the transcript belongs to, as the chat page passes it. */
function renderLink(href = `${FILE}:20`, onFileOpen = vi.fn(), slotKey?: string) {
  render(<MarkdownRenderer content={`Look at [app.ts](${href}) first.`} onFileOpen={onFileOpen} slotKey={slotKey} />)
  return onFileOpen
}

/** One anchor wired as `MdAnchor` wires the hook, for a context the renderer
 *  does not expose: a streaming message. */
function PeekProbe() {
  const peek = useFilePeek({ path: FILE, line: 20 }, 'probe-peek')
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
    const first = Array.from({ length: FILE_PEEK_MAX_IN_FLIGHT }, (_, i) => fetchFilePeek(`${FILE}${i}`, range, 20))
    expect(__filePeekInFlight()).toBe(FILE_PEEK_MAX_IN_FLIGHT)
    await expect(fetchFilePeek(`${FILE}-one-more`, range, 20)).rejects.toBeInstanceOf(FilePeekBusy)
    expect(fetchMock).toHaveBeenCalledTimes(FILE_PEEK_MAX_IN_FLIGHT)
    for (const resolve of pending) resolve(new Response('a\nb\n', { status: 200, headers: { 'X-Line-Start': '16' } }))
    await Promise.all(first)
    expect(__filePeekInFlight()).toBe(0)
  })

  it('shows nothing for a gateway that answers the whole file without the window headers', async () => {
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response('whole file\n', { status: 200 }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20), 20)).toEqual({ ok: false, lines: [], start: 0 })
  })

  it('shows nothing for a non-2xx answer even when it carries the window headers', async () => {
    // Everything but the status would make a card: the full window, headers and all.
    const body = Array.from({ length: 12 }, (_, i) => `line ${16 + i}`).join('\n') + '\n'
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response(body, { status: 403, headers: { 'X-Line-Start': '16', 'X-Line-End': '27' } }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20), 20)).toEqual({ ok: false, lines: [], start: 0 })
  })

  it('shows nothing when the window cap cut the body, and when the body stops before the referenced line', async () => {
    // The cap stopped the body short and the gateway said so.
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response('line 16\nline 17\n', {
      status: 200, headers: { 'X-Line-Start': '16', 'X-Line-End': '17', 'X-Window-Truncated': 'true' },
    }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20), 20)).toEqual({ ok: false, lines: [], start: 0 })
    // A short file: the body ends at line 18, the link named line 20.
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response('line 16\nline 17\nline 18\n', {
      status: 200, headers: { 'X-Line-Start': '16', 'X-Line-End': '18' },
    }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20), 20)).toEqual({ ok: false, lines: [], start: 0 })
    // The referenced line is the last one the body holds: that is a card.
    expect(await fetchFilePeek(FILE, filePeekWindow(18), 18)).toMatchObject({ ok: true, start: 16, lines: ['line 16', 'line 17', 'line 18'] })
  })

  it('shows nothing for a window cut from a redacted body, whose lines are not numbered as the file is written', async () => {
    // A whole valid window with the headers; `X-Redacted` alone refuses the
    // card (the test fails with that check removed).
    const body = Array.from({ length: 12 }, (_, i) => `line ${16 + i}`).join('\n') + '\n'
    globalThis.fetch = vi.fn(() => Promise.resolve(new Response(body, {
      status: 200, headers: { 'X-Line-Start': '16', 'X-Line-End': '27', 'X-Line-Total': '40', 'X-Redacted': 'true' },
    }))) as unknown as typeof fetch
    expect(await fetchFilePeek(FILE, filePeekWindow(20), 20)).toEqual({ ok: false, lines: [], start: 0 })
  })

  it('reads on behalf of the chat it was given, and keys the window on that chat', async () => {
    const fetchMock = vi.fn(() => Promise.resolve(new Response('', { status: 403 })))
    globalThis.fetch = fetchMock as unknown as typeof fetch
    await fetchFilePeek(FILE, filePeekWindow(20), 20, undefined, 'chat-7')
    await fetchFilePeek(FILE, filePeekWindow(20), 20)
    const urls = fetchMock.mock.calls.map(c => new URL(String((c as unknown[])[0]), 'http://dashboard.test'))
    expect(urls[0].searchParams.get('slot')).toBe('chat-7')
    expect(urls[1].searchParams.get('slot')).toBeNull()
    // Two chats never share a cached window: one the gateway refuses must not
    // show what another chat's hover put in the cache.
    expect(filePeekQueryKey(FILE, filePeekWindow(20), 'chat-7')).not.toEqual(filePeekQueryKey(FILE, filePeekWindow(20), 'chat-8'))
    expect(filePeekQueryKey(FILE, filePeekWindow(20), 'chat-7')).toEqual(['file-peek', FILE, 16, 27, 'chat-7'])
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
      <SubagentCompletionCard message={{ role: 'subagent', content: subagent, cls: '' }} onFileOpen={vi.fn()} slotKey="chat-7" />,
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
      <WorkflowCompletionCard message={{ role: 'assistant', content: workflow, cls: '' }} onFileOpen={vi.fn()} slotKey="chat-7" />,
      { store },
    )
    fireEvent.click(screen.getByText('Show result'))
    await flush()
    rest(screen.getByRole('link', { name: 'app.ts' }))
    await flush()
    expect(reads).toHaveLength(2)
    expect(reads[1].searchParams.get('slot')).toBe('chat-7')
  })

  it('shows nothing, and asks once, when the gateway refuses the read', async () => {
    const reads = stubGateway({ status: 403 })
    renderLink()
    await flush()
    const link = screen.getByRole('link', { name: 'app.ts' })
    rest(link)
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    fireEvent.pointerOut(link, mouse)
    act(() => { vi.advanceTimersByTime(FILE_PEEK_CLOSE_MS) })
    rest(link)
    await flush()
    expect(screen.queryByTestId('file-peek-panel')).toBeNull()
    expect(reads).toHaveLength(1)
  })

  it('shows nothing for a binary file and for a gateway without the line window', async () => {
    stubGateway({ binary: true })
    const { unmount } = render(<MarkdownRenderer content={`See [logo](/home/me/repo/src/app.ts:1).`} onFileOpen={vi.fn()} />)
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
    render(<MarkdownRenderer content={`Read [app.ts](${FILE}:20) and [the docs](https://example.com/docs).`} onFileOpen={vi.fn()} />)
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
})
