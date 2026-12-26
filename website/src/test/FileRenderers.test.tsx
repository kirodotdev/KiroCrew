import { describe, it, expect, vi, beforeAll, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { columnLetter, CsvViewer, detectFileType, HtmlViewer, JsonlViewer, JsonViewer, OfficeViewer, SheetViewer } from '../components/FileRenderers'
import { installInitialResizeObserver } from './initialResizeObserver'
import { consumeChatHandoff, installSoftNavigate, __resetNavSeamForTests } from '../utils/errorReport'

// `useCanOpenFile` reads both of these, and it is the gate deciding whether the
// Open button exists at all. Drive them explicitly: on the test host they would
// otherwise resolve from a live /api/branding call.
const brandingEnv = vi.hoisted(() => ({ directLocal: true, desktopLauncher: true }))
const platformEnv = vi.hoisted(() => ({ value: 'other' as 'other' | 'darwin' | 'windows' }))

// Every test in this file starts on a local session with a non-Windows
// gateway, whatever order the tests run in. A test that needs a remote
// session or a Windows gateway sets that in its own body.
beforeEach(() => {
  brandingEnv.directLocal = true
  brandingEnv.desktopLauncher = true
  platformEnv.value = 'other'
})

vi.mock('../hooks/useBranding', () => ({
  useBranding: () => ({
    botName: 'Test', avatar: '',
    directLocal: brandingEnv.directLocal,
    desktopLauncher: brandingEnv.desktopLauncher,
  }),
}))

vi.mock('../hooks/useGatewayPlatform', () => ({
  useGatewayPlatform: () => platformEnv.value,
}))

// The browser renderer (@silurus/ooxml: WASM + canvas) cannot run in jsdom.
// Each test that reaches it sets what it answers; the default throws, which is
// the "browser cannot draw this deck" fallback every other deck test relies on.
const deckRender = vi.hoisted(() => ({ impl: null as null | ((bytes: ArrayBuffer, legacy: boolean) => Promise<unknown>) }))
vi.mock('../components/officeDeckRender', () => ({
  renderDeckInBrowser: (bytes: ArrayBuffer, legacy: boolean) =>
    deckRender.impl ? deckRender.impl(bytes, legacy) : Promise.reject(new Error('no canvas in jsdom')),
}))
// The workbook and document viewers, likewise: the default throws, so the panel
// shows its grid or text preview, which is what the tests below check.
const docRender = vi.hoisted(() => ({ impl: null as null | ((kind: string) => Promise<unknown>) }))
const stubViewer = () => ({ destroy: () => {}, setScale: () => {}, fitWidth: () => {}, getScale: () => 1 })
vi.mock('../components/officeDocRender', () => ({
  mountOfficeDoc: (_host: HTMLElement, _bytes: ArrayBuffer, kind: string) =>
    docRender.impl ? docRender.impl(kind) : Promise.reject(new Error('no canvas in jsdom')),
}))
beforeEach(() => { deckRender.impl = null; docRender.impl = null })

// Only `revealPath` is stubbed: the other viewers in this file talk to the
// server through `fetch`, so a partial mock keeps their paths real.
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { ...actual.api, revealPath: vi.fn() } }
})

// Resolves TRUE by default: the real signature is `Promise<boolean>` and a bare
// `vi.fn()` returns undefined, which would read as a FAILED clipboard write.
vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn().mockResolvedValue(true),
}))

import { api } from '../api/client'
import { copyToClipboard } from '../utils/clipboard'
import { ApiError } from '../api/apiError'
import { i18nT } from '../i18n/t'
import { i18next } from '../i18n/all'

// The panel loads the Office preview on demand (LazyOfficeDocPreview). Its first
// import is slow in a test run, so it happens here, outside any test's wait.
beforeAll(async () => { await import('../components/OfficeDocPreview') }, 30_000)

describe('detectFileType', () => {
  it('returns jsonl for .jsonl files', () => {
    expect(detectFileType('data.jsonl')).toBe('jsonl')
    expect(detectFileType('/path/to/session.jsonl')).toBe('jsonl')
  })

  it('returns json for .json files (not jsonl)', () => {
    expect(detectFileType('config.json')).toBe('json')
  })

  it('returns sheet for OOXML spreadsheets (inline preview via /api/file-sheet)', () => {
    expect(detectFileType('workbook.xlsx')).toBe('sheet')
    expect(detectFileType('macros.xlsm')).toBe('sheet')
    // Case-insensitive on extension.
    expect(detectFileType('/tmp/NVDA_DCF_Model.XLSX')).toBe('sheet')
  })

  it('returns office for OOXML and legacy Office extensions', () => {
    // OOXML (ZIP-based) — the specific formats that motivated this fix.
    expect(detectFileType('report.docx')).toBe('office')
    expect(detectFileType('deck.pptx')).toBe('office')
    // Legacy OLE compound files. .xls stays here: openpyxl reads OOXML only,
    // so legacy spreadsheets keep the download card instead of a broken grid.
    expect(detectFileType('old.doc')).toBe('office')
    expect(detectFileType('old.xls')).toBe('office')
    expect(detectFileType('old.ppt')).toBe('office')
    // OpenDocument formats — including .ods, which openpyxl cannot parse.
    expect(detectFileType('doc.odt')).toBe('office')
    expect(detectFileType('sheet.ods')).toBe('office')
    expect(detectFileType('slides.odp')).toBe('office')
    // Case-insensitive on extension.
    expect(detectFileType('/tmp/quarterly-report.DOCX')).toBe('office')
  })

  it('keeps pdf routed to pdf (not office) so browser inline preview still works', () => {
    // .pdf has its own PdfViewer that iframes /api/file-raw. It must NOT be
    // reclassified as 'office' or the download-only card would replace the
    // working inline preview.
    expect(detectFileType('paper.pdf')).toBe('pdf')
  })
})

describe('viewer count notices', () => {
  it('groups the CSV row total in the truncation notice', () => {
    const csv = ['name', ...Array.from({ length: 1234 }, (_, i) => `r${i}`)].join('\n')
    render(<CsvViewer content={csv} filePath="/ws/data.csv" />)
    expect(screen.getByText('Showing 500 of 1,234 rows')).toBeInTheDocument()
  })

  it('groups the JSONL line count and the remaining count', () => {
    const lines = Array.from({ length: 1500 }, (_, i) => JSON.stringify({ i }))
    render(<JsonlViewer content={lines.join('\n')} />)
    expect(screen.getByText('1,500 lines')).toBeInTheDocument()
    expect(screen.getByText(/\(1,400 remaining\)/)).toBeInTheDocument()
  })

  it('groups the raw content length of unparseable JSON in the active language', async () => {
    // Restored even when the test times out, which skips a `finally`.
    onTestFinished(async () => { await i18next.changeLanguage('en') })
    await i18next.changeLanguage('de')
    render(<JsonViewer content={'{' + 'x'.repeat(12344)} />)
    expect(screen.getByText('Rohinhalt wird angezeigt (12.345 Zeichen, davon die ersten 2.000)')).toBeInTheDocument()
  })
})

describe('JsonlViewer', () => {
  it('renders line count and initial page of lines', () => {
    const content = '{"a":1}\n{"b":2}\n{"c":3}\n'
    render(<JsonlViewer content={content} />)
    expect(screen.getByText('3 lines')).toBeInTheDocument()
  })

  it('shows remaining count when more lines exist than page size', () => {
    const lines = Array.from({ length: 150 }, (_, i) => JSON.stringify({ i }))
    render(<JsonlViewer content={lines.join('\n')} />)
    expect(screen.getByText('150 lines')).toBeInTheDocument()
    expect(screen.getByText(/50 remaining/)).toBeInTheDocument()
  })

  it('skips empty lines', () => {
    const content = '{"a":1}\n\n\n{"b":2}\n'
    render(<JsonlViewer content={content} />)
    expect(screen.getByText('2 lines')).toBeInTheDocument()
  })
})

describe('HtmlViewer', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('gives the preview frame its own compositing layer so a skipped first paint cannot blank it', async () => {
    vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/d1/tok' })
    const { container } = render(<HtmlViewer content="<p>preview</p>" />)
    await waitFor(() => expect(container.querySelector('iframe')).not.toBeNull())
    const iframe = container.querySelector('iframe') as HTMLIFrameElement
    expect(iframe.style.transform).toBe('translateZ(0)')
    // The isolation contract must survive the style change: an empty sandbox
    // is what keeps the previewed document inert.
    expect(iframe.getAttribute('sandbox')).toBe('')
  })

  it('loads the file from a minted URL, not srcdoc, so a #section link stays in the file', async () => {
    const mint = vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/d1/tok' })
    const html = '<a href="#p0">go</a><section id="p0">x</section>'
    const { container } = render(<HtmlViewer content={html} />)
    await waitFor(() => expect(container.querySelector('iframe')).not.toBeNull())
    const iframe = container.querySelector('iframe') as HTMLIFrameElement
    expect(mint).toHaveBeenCalledWith(html)
    expect(iframe.getAttribute('src')).toBe('/sandbox-doc/d1/tok')
    expect(iframe.hasAttribute('srcdoc')).toBe(false)
  })

  it('shows an empty file as an empty page instead of rendering forever', async () => {
    const mint = vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/e/tok' })
    const { container } = render(<HtmlViewer content="" />)
    await waitFor(() => expect(container.querySelector('iframe')).not.toBeNull())
    expect(mint).toHaveBeenCalledWith('<html>')
  })

  it('draws its status text on the theme surface, keeping white only behind the page', async () => {
    let fail: (e: Error) => void = () => {}
    vi.spyOn(api, 'sandboxDocUrl')
      .mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
      .mockResolvedValueOnce({ url: '/sandbox-doc/w/tok' })
    const { container } = render(<HtmlViewer content="<p>x</p>" />)
    // "Rendering…" and the failure line are theme-coloured text: a white surface
    // under them is pale-on-white in a dark theme.
    const box = screen.getByTestId('html-preview-status')
    expect(box).toHaveTextContent(/Rendering/)
    expect(box.className).not.toMatch(/\bbg-white\b/)
    expect(box.className).toMatch(/\bbg-bg\b/)
    await act(async () => { fail(new Error('full')) })
    expect(await screen.findByRole('button', { name: /retry/i })).toBeTruthy()
    expect(screen.getByTestId('html-preview-status').className).not.toMatch(/\bbg-white\b/)
    fireEvent.click(screen.getByRole('button', { name: /retry/i }))
    await waitFor(() => expect(container.querySelector('iframe')).not.toBeNull())
    const iframe = container.querySelector('iframe') as HTMLIFrameElement
    expect(iframe.className).toMatch(/\bbg-white\b/)
    expect((iframe.parentElement as HTMLElement).className).not.toMatch(/\bbg-white\b/)
  })

  it('says so when a changed file cannot be minted, over the page still showing', async () => {
    vi.spyOn(api, 'sandboxDocUrl')
      .mockResolvedValueOnce({ url: '/sandbox-doc/a/tok' })
      .mockRejectedValueOnce(new Error('full'))
    const { container, rerender } = render(<HtmlViewer content="<p>A</p>" />)
    await waitFor(() => expect(container.querySelector('iframe')).not.toBeNull())
    expect(screen.queryByRole('button')).toBeNull()
    rerender(<HtmlViewer content="<p>B</p>" />)
    // The old page stays, with the failure and a Retry over it.
    expect(await screen.findByRole('button', { name: /retry/i })).toBeTruthy()
    expect(container.querySelector('iframe')).not.toBeNull()
  })

  it('reports a mint that never answers as an error with a retry', async () => {
    vi.useFakeTimers()
    try {
      vi.spyOn(api, 'sandboxDocUrl').mockImplementation(() => new Promise(() => {}))
      render(<HtmlViewer content="<p>x</p>" />)
      expect(screen.queryByRole('alert')).toBeNull()
      // Past useSandboxDoc's 15 s pending ceiling.
      await act(async () => { vi.advanceTimersByTime(16_000) })
      expect(screen.getByRole('alert')).toBeTruthy()
      expect(screen.getByRole('button', { name: /retry/i })).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  it('offers a retry when the URL cannot be minted', async () => {
    const mint = vi.spyOn(api, 'sandboxDocUrl')
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValue({ url: '/sandbox-doc/d2/tok' })
    const { container } = render(<HtmlViewer content="<p>x</p>" />)
    const retry = await screen.findByRole('button', { name: /retry/i })
    expect(container.querySelector('iframe')).toBeNull()
    fireEvent.click(retry)
    await waitFor(() => expect(container.querySelector('iframe')).not.toBeNull())
    expect(mint).toHaveBeenCalledTimes(2)
  })

  it('mints the file again when the frame comes back to its spent single-use URL', async () => {
    const mint = vi.spyOn(api, 'sandboxDocUrl')
      .mockResolvedValueOnce({ url: '/sandbox-doc/b1/tok' })
      .mockResolvedValue({ url: '/sandbox-doc/b2/tok' })
    const { container } = render(<HtmlViewer content="<p>x</p>" />)
    await waitFor(() => expect(container.querySelector('iframe')).not.toBeNull())
    const iframe = container.querySelector('iframe') as HTMLIFrameElement
    // The first load is the document itself: nothing to recover.
    fireEvent.load(iframe)
    expect(mint).toHaveBeenCalledTimes(1)
    // A second load of the same URL (Back, a reload) lands on the 404.
    fireEvent.load(iframe)
    await waitFor(() => expect(mint).toHaveBeenCalledTimes(2))
    // The fresh URL's first load is not a repeat, so the re-mint does not loop.
    await act(async () => { fireEvent.load(iframe) })
    expect(mint).toHaveBeenCalledTimes(2)
  })
})

/** OfficeViewer (and SheetViewer's fallback card, which renders it) fetch via
 *  React Query, so renders need a QueryClientProvider. Fresh client per render
 *  keeps the per-filePath query cache from leaking between tests; retry
 *  disabled so error paths settle in one pass. */
function renderWithQuery(ui: ReactNode) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>)
}

describe('OfficeViewer', () => {
  const realFetch = globalThis.fetch


  /** Stub /api/file-office-preview with a Response-shaped object. Mirrors the
   *  pattern used in MarkdownRenderer.test.tsx for the file-read HEAD probe. */
  function stubPreview(body: { text?: string; truncated?: boolean; error?: string; slides?: { index: number; text: string }[] } | null, ok = true, status = 200) {
    globalThis.fetch = vi.fn(() =>
      Promise.resolve({
        ok,
        status,
        json: () => Promise.resolve(body ?? {}),
      } as unknown as Response),
    ) as unknown as typeof fetch
  }

  /** Route by endpoint: the slide renderer asks /api/file-office-slides first
   *  and the text viewer /api/file-office-preview; a deck exercises both. */
  function stubByUrl(routes: Record<string, { body?: unknown; ok?: boolean; status?: number }>) {
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      const key = Object.keys(routes).find(k => url.includes(k))
      const route = key ? routes[key] : { ok: false, status: 404 }
      return Promise.resolve({
        ok: route.ok ?? true,
        status: route.status ?? (route.ok === false ? 500 : 200),
        json: () => Promise.resolve(route.body ?? {}),
      } as unknown as Response)
    }) as unknown as typeof fetch
  }

  afterEach(() => {
    globalThis.fetch = realFetch
    vi.restoreAllMocks()
  })

  it('renders the plaintext preview when /api/file-office-preview returns text', async () => {
    // The component's decision about which UI state to render is driven
    // entirely by (ok, body.text) — matches the backend contract
    // in `api_file_office_preview`.
    stubPreview({
      text: 'Introduction\n\nThis is the first paragraph of the document.',
      truncated: false,
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/quarterly-report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByText(/Introduction/)).toBeInTheDocument()
    }, { timeout: 5000 })
    expect(screen.getByText(/first paragraph/)).toBeInTheDocument()
    // Compact "Download original" affordance is present beneath the preview,
    // not the full-size button — this is the preview state.
    expect(screen.getByRole('link', { name: /quarterly-report\.docx/i })).toBeInTheDocument()
    expect(screen.getByText('Download original')).toBeInTheDocument()
  })

  it('renders a .pptx as a slide outline when the host has no LibreOffice, naming the install command', async () => {
    // Without LibreOffice on the machine the gateway runs on, the slides endpoint answers
    // `unavailable`; the deck then renders as its text outline UNDER a row that
    // says why and shows the gateway's own install hint. A deck shown as text
    // with no explanation reads as "the panel failed to render my slides".
    stubByUrl({
      '/api/file-office-slides': { body: { status: 'unavailable', reason: 'soffice_unavailable', hint: 'sudo apt install libreoffice' } },
      '/api/file-office-preview': {
        body: {
          text: '--- Slide 1 ---\nRoadmap\nQ3 goals\n\n--- Slide 3 ---\nRisks',
          truncated: false,
          slides: [
            { index: 1, text: 'Roadmap\nQ3 goals' },
            { index: 3, text: 'Risks' },
          ],
        },
      },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/roadmap.pptx" />)
    await waitFor(() => {
      expect(screen.getByTestId('office-slide-outline')).toBeInTheDocument()
    })
    const degrade = screen.getByTestId('office-slides-degrade')
    expect(degrade).toHaveTextContent(/need LibreOffice on the machine Kiro Crew runs on/)
    expect(degrade).toHaveTextContent('sudo apt install libreoffice')
    expect(screen.queryByTestId('office-slides')).toBeNull()
    // The remedy is a hand-off, not only a command to copy: the button stages a
    // prompt naming the gateway's own install command and opens the chat. The
    // user reads and sends it; nothing runs on the click itself.
    const navigated: string[] = []
    installSoftNavigate(to => { navigated.push(to) })
    try {
      fireEvent.click(screen.getByRole('button', { name: /ask the agent to install it/i }))
      const prompt = consumeChatHandoff()
      expect(prompt).toContain('LibreOffice')
      expect(prompt).toContain('sudo apt install libreoffice')
      expect(navigated).toEqual(['/chat'])
    } finally {
      __resetNavSeamForTests()
    }
    expect(screen.getByText(/Text outline only/)).toBeInTheDocument()
    // Deck numbering, not a renumbering: slide 2 carried no text.
    expect(screen.getByRole('region', { name: 'Slide 1' })).toHaveTextContent('Roadmap')
    expect(screen.getByRole('region', { name: 'Slide 3' })).toHaveTextContent('Risks')
    expect(screen.queryByRole('region', { name: 'Slide 2' })).toBeNull()
    // The flat separator string is NOT what renders — it would duplicate the headings.
    expect(screen.queryByText(/--- Slide 1 ---/)).toBeNull()
    expect(screen.getByText('Download original')).toBeInTheDocument()
  })

  it('says why a deck the render refused on content grounds shows only its redacted outline', async () => {
    // A slide is a picture of the deck's text and cannot be redacted after the
    // fact, so a credential-bearing deck answers `unavailable` with
    // `content_redacted`. The row names that reason -- not a missing LibreOffice
    // -- and offers no install hand-off, because installing anything would not
    // change the answer.
    stubByUrl({
      '/api/file-office-slides': { body: { status: 'unavailable', reason: 'content_redacted' } },
      '/api/file-office-preview': {
        body: { text: '--- Slide 1 ---\nKey: [REDACTED: credential]', slides: [{ index: 1, text: 'Key: [REDACTED: credential]' }] },
      },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/secrets.pptx" />)
    await waitFor(() => {
      expect(screen.getByTestId('office-slide-outline')).toBeInTheDocument()
    })
    const degrade = screen.getByTestId('office-slides-degrade')
    expect(degrade).toHaveTextContent(/looks like a credential/)
    expect(degrade).not.toHaveTextContent(/LibreOffice/)
    expect(screen.queryByTestId('office-slides-ask-install')).toBeNull()
    expect(screen.queryByTestId('office-slides')).toBeNull()
  })

  it('draws a .ppt in the browser first and never asks the gateway to render it', async () => {
    const legacyFlags: boolean[] = []
    deckRender.impl = async (_bytes, legacy) => {
      legacyFlags.push(legacy)
      return {
        count: 2, truncated: false,
        slides: [1, 2].map(n => ({ n, width: 1280, height: 720, blob: new Blob([`png-${n}`], { type: 'image/png' }) })),
      }
    }
    const made: string[] = []
    const revoked: string[] = []
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => { const u = `blob:test/${made.length + 1}`; made.push(u); return u })
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(u => { revoked.push(u) })
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/file-office-deck')) {
        return Promise.resolve({ ok: true, status: 200, arrayBuffer: () => Promise.resolve(new ArrayBuffer(8)) } as unknown as Response)
      }
      return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) } as unknown as Response)
    }) as unknown as typeof fetch
    const view = renderWithQuery(<OfficeViewer filePath="/home/user/decks/old.ppt" />)
    // Awaits the deck fetch, the lazy import of officeDeckRender, the query
    // publishing its result and the object-URL effect: past the 1 s default on
    // a loaded worker, so the deadline is explicit.
    await waitFor(() => {
      expect(screen.getByRole('img', { name: 'Slide 1 of 2' })).toHaveAttribute('src', 'blob:test/1')
    }, { timeout: 10_000 })
    expect(legacyFlags).toEqual([true])
    const calls = (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map(c => String(c[0]))
    expect(calls.some(u => u.includes('/api/file-office-slides'))).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Next slide' }))
    expect(screen.getByRole('img', { name: 'Slide 2 of 2' })).toHaveAttribute('src', 'blob:test/2')
    // The object URLs live as long as the pager: closing it releases them.
    view.unmount()
    expect(revoked).toEqual(expect.arrayContaining(made))
  })

  it('shows the redacted outline when the gateway refuses the deck bytes', async () => {
    deckRender.impl = () => { throw new Error('must not draw a refused deck') }
    stubByUrl({
      '/api/file-office-deck': { ok: false, status: 403, body: { code: 'content_redacted' } },
      '/api/file-office-preview': { body: { text: 'redacted', truncated: false, slides: [{ index: 1, text: '[REDACTED]' }] } },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/leaky.pptx" />)
    // Awaits the deck fetch, its refusal, the query result and the outline fetch.
    await waitFor(() => {
      expect(screen.getByTestId('office-slides-degrade')).toHaveTextContent(/credential/i)
    }, { timeout: 10_000 })
    const calls = (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map(c => String(c[0]))
    expect(calls.some(u => u.includes('/api/file-office-slides'))).toBe(false)
    expect(screen.queryByTestId('office-slides')).toBeNull()
  })

  it('renders a .pptx as pictures with a pager when the host rendered it', async () => {
    stubByUrl({
      '/api/file-office-slides': {
        body: {
          status: 'ready', digest: 'a'.repeat(64), count: 3, truncated: false,
          slides: [
            { n: 1, width: 1280, height: 720 },
            { n: 2, width: 1280, height: 720 },
            { n: 3, width: 1280, height: 720 },
          ],
        },
      },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/roadmap.pptx" />)
    await waitFor(() => {
      expect(screen.getByTestId('office-slides')).toBeInTheDocument()
    })
    // Once the slides are ready the outline that stood in while they rendered
    // is gone, and so is the "Rendering slides" row: the deck is shown as slides.
    expect(screen.queryByTestId('office-slide-outline')).toBeNull()
    expect(screen.queryByTestId('office-slides-degrade')).toBeNull()
    // Stage shows slide 1 from the slide endpoint, with the deck's numbering.
    const stage = screen.getByRole('img', { name: 'Slide 1 of 3' })
    expect(stage).toHaveAttribute('src', expect.stringContaining('/api/file-office-slide?path='))
    expect(stage).toHaveAttribute('src', expect.stringContaining('&n=1'))
    // Pinned to the manifest's digest, so an edited deck never gets a browser-cached slide.
    expect(stage).toHaveAttribute('src', expect.stringContaining('&digest=' + 'a'.repeat(64)))
    expect(screen.getByRole('button', { name: 'Previous slide' })).toBeDisabled()
    // Next pages forward; the thumbstrip tracks the selection.
    fireEvent.click(screen.getByRole('button', { name: 'Next slide' }))
    expect(screen.getByRole('img', { name: 'Slide 2 of 3' })).toHaveAttribute('src', expect.stringContaining('&n=2'))
    expect(screen.getByRole('option', { name: 'Slide 2 of 3' })).toHaveAttribute('aria-selected', 'true')
    // A thumbnail jumps straight to its slide, and the last slide disables Next.
    fireEvent.click(screen.getByRole('option', { name: 'Slide 3 of 3' }))
    expect(screen.getByRole('img', { name: 'Slide 3 of 3' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Next slide' })).toBeDisabled()
    // Keyboard paging works from inside the pager.
    fireEvent.keyDown(screen.getByTestId('office-slides'), { key: 'Home' })
    expect(screen.getByRole('img', { name: 'Slide 1 of 3' })).toBeInTheDocument()
    fireEvent.keyDown(screen.getByTestId('office-slides'), { key: 'ArrowRight' })
    expect(screen.getByRole('img', { name: 'Slide 2 of 3' })).toBeInTheDocument()
    // The card's actions stay reachable beneath the pager.
    expect(screen.getByText('Download original')).toBeInTheDocument()
  })

  it('keeps keyboard focus on the slide pager when Previous or Next goes disabled', async () => {
    stubByUrl({
      '/api/file-office-slides': {
        body: {
          status: 'ready', digest: 'd'.repeat(64), count: 2, truncated: false,
          slides: [{ n: 1, width: 1280, height: 720 }, { n: 2, width: 1280, height: 720 }],
        },
      },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/roadmap.pptx" />)
    await waitFor(() => {
      expect(screen.getByTestId('office-slides')).toBeInTheDocument()
    })
    const next = screen.getByRole('button', { name: 'Next slide' })
    const prev = screen.getByRole('button', { name: 'Previous slide' })
    // Next onto the last slide disables Next, so focus moves to Previous.
    act(() => { next.focus() })
    fireEvent.click(next)
    expect(next).toBeDisabled()
    await waitFor(() => expect(document.activeElement).toBe(prev))
    // The arrow key back onto the first slide disables Previous, so focus moves to Next.
    fireEvent.keyDown(prev, { key: 'ArrowLeft' })
    expect(prev).toBeDisabled()
    await waitFor(() => expect(document.activeElement).toBe(next))
    // A key pressed on a thumbnail pages without moving focus off it.
    const thumb = screen.getByRole('option', { name: 'Slide 1 of 2' })
    act(() => { thumb.focus() })
    fireEvent.keyDown(thumb, { key: 'End' })
    expect(next).toBeDisabled()
    expect(document.activeElement).toBe(thumb)
  })

  it('moves no focus later for a slide key that turned no slide', async () => {
    stubByUrl({
      '/api/file-office-slides': {
        body: {
          status: 'ready', digest: 'd'.repeat(64), count: 2, truncated: false,
          slides: [{ n: 1, width: 1280, height: 720 }, { n: 2, width: 1280, height: 720 }],
        },
      },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/roadmap.pptx" />)
    await waitFor(() => {
      expect(screen.getByTestId('office-slides')).toBeInTheDocument()
    })
    const next = screen.getByRole('button', { name: 'Next slide' })
    // Home on the first slide turns no slide.
    act(() => { next.focus() })
    fireEvent.keyDown(next, { key: 'Home' })
    // Focus leaves the pager, then the pager re-renders for another reason.
    act(() => { next.blur() })
    fireEvent.error(screen.getByRole('img', { name: 'Slide 1 of 2' }))
    expect(screen.getByTestId('office-slide-load-error')).toBeInTheDocument()
    expect(document.activeElement).toBe(document.body)
  })

  it('keeps a failed Open on the compact card in its own row above the two file actions', async () => {
    // Inside the pager footer the card is compact. A failed Open renders the
    // shared notice (its own Ask the agent and dismiss controls) as a row of
    // its own, so the row with Open and Download never carries more than two.
    stubByUrl({
      '/api/file-office-slides': {
        body: { status: 'ready', digest: 'c'.repeat(64), count: 1, truncated: false, slides: [{ n: 1, width: 1280, height: 720 }] },
      },
    })
    vi.mocked(api.revealPath).mockRejectedValue(new ApiError(500, 'boom'))
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/roadmap.pptx" />)
    await waitFor(() => {
      expect(screen.getByTestId('office-slides')).toBeInTheDocument()
    })
    const open = screen.getByRole('button', { name: /open with default app/i })
    fireEvent.click(open)
    const notice = await screen.findByTestId('office-card-open-error')
    expect(notice.parentElement).not.toBe(open.parentElement)
    expect(open.parentElement?.querySelectorAll('button, a')).toHaveLength(2)
  })

  it('replaces a slide that fails to load with an ErrorNotice and a way to render again', async () => {
    // The slide endpoint answers 409 after an edit and 404 after eviction; the
    // <img> only knows it failed. A broken image is a dead end, so the stage
    // shows the shared notice (agent hand-off included) and a button that asks
    // for the manifest again -- a changed deck gets its new digest, an evicted
    // one is rendered again.
    stubByUrl({
      '/api/file-office-slides': {
        body: { status: 'ready', digest: 'b'.repeat(64), count: 2, truncated: false, slides: [{ n: 1, width: 1280, height: 720 }, { n: 2, width: 1280, height: 720 }] },
      },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/roadmap.pptx" />)
    await waitFor(() => {
      expect(screen.getByTestId('office-slides')).toBeInTheDocument()
    })
    const before = (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.filter(c => String(c[0]).includes('/api/file-office-slides')).length
    fireEvent.error(screen.getByRole('img', { name: 'Slide 1 of 2' }))
    expect(screen.getByTestId('office-slide-load-error')).toHaveTextContent(/Slide 1 did not load/)
    expect(screen.getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
    // Paging away still works: slide 2 is untouched by slide 1's failure.
    fireEvent.click(screen.getByRole('button', { name: 'Next slide' }))
    expect(screen.getByRole('img', { name: 'Slide 2 of 2' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Previous slide' }))
    fireEvent.click(screen.getByRole('button', { name: 'Render slides again' }))
    await waitFor(() => {
      const after = (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.filter(c => String(c[0]).includes('/api/file-office-slides')).length
      expect(after).toBeGreaterThan(before)
    })
  })

  it('falls back to the text outline with an ErrorNotice carrying the server reason when rendering errors', async () => {
    stubByUrl({
      '/api/file-office-slides': { ok: false, status: 502, body: { error: 'could not render slides', code: 'convert_failed', detail: 'soffice exited 77' } },
      '/api/file-office-preview': { body: { text: '--- Slide 1 ---\nOnly text', slides: [{ index: 1, text: 'Only text' }] } },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/broken.pptx" />)
    await waitFor(() => {
      expect(screen.getByTestId('office-slide-outline')).toBeInTheDocument()
    })
    // A failed render is an error: the shared notice, with the server's reason
    // and code preserved, and the agent hand-off beside it.
    const notice = screen.getByTestId('office-slides-render-error')
    expect(notice).toHaveTextContent(/could not be rendered/)
    expect(notice).toHaveTextContent('could not render slides: soffice exited 77 (convert_failed)')
  })

  it('shows the text outline under a rendering row while the first render runs', async () => {
    // The manifest fetch never resolves here: the panel must not sit blank on
    // a spinner for the ~30 s a cold conversion takes when the outline is instant.
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      if (url.includes('/api/file-office-slides')) return new Promise<Response>(() => {})
      return Promise.resolve({
        ok: true, status: 200,
        json: () => Promise.resolve({ text: '--- Slide 1 ---\nInstant text', slides: [{ index: 1, text: 'Instant text' }] }),
      } as unknown as Response)
    }) as unknown as typeof fetch
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/slow.pptx" />)
    await waitFor(() => {
      expect(screen.getByTestId('office-slide-outline')).toBeInTheDocument()
    })
    expect(screen.getByTestId('office-slides-degrade')).toHaveTextContent(/Rendering slides/)
    expect(screen.getByText('Instant text')).toBeInTheDocument()
  })

  it('shows the download card under the degrade row for a legacy .ppt without LibreOffice', async () => {
    // .ppt has no XML for the text outline (415 from the preview endpoint is
    // short-circuited client-side), so without soffice the card is all there
    // is -- but the row still says what would make slides appear.
    stubByUrl({
      '/api/file-office-slides': { body: { status: 'unavailable', reason: 'soffice_unavailable', hint: 'brew install --cask libreoffice' } },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/legacy.ppt" />)
    await waitFor(() => {
      expect(screen.getByTestId('office-slides-degrade')).toBeInTheDocument()
    })
    expect(screen.getByText('legacy.ppt')).toBeInTheDocument()
    expect(screen.getByText('Download')).toBeInTheDocument()
  })

  it('does not ask the slides endpoint for a .docx', async () => {
    stubByUrl({ '/api/file-office-preview': { body: { text: 'Introduction', truncated: false } } })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByText('Introduction')).toBeInTheDocument()
    }, { timeout: 5000 })
    const urls = (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map(c => String(c[0]))
    expect(urls.some(u => u.includes('/api/file-office-slides'))).toBe(false)
    expect(screen.queryByTestId('office-slides-degrade')).toBeNull()
  })

  it('draws a .docx as pages in the browser when the viewer opens it', async () => {
    let kindDrawn = ''
    docRender.impl = async (kind) => { kindDrawn = kind; return stubViewer() }
    globalThis.fetch = vi.fn(() => Promise.resolve({
      ok: true, status: 200, arrayBuffer: () => Promise.resolve(new ArrayBuffer(4)), json: () => Promise.resolve({}),
    } as unknown as Response)) as unknown as typeof fetch
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/report.docx" />)
    // Chain: the bytes query, the lazy import of officeDocRender, the mount, then a state update.
    await waitFor(() => expect(screen.getByTestId('office-doc-preview')).not.toHaveClass('invisible'), { timeout: 5000 })
    expect(kindDrawn).toBe('docx')
    // The drawn pages keep the text preview's pinned Open / Download card.
    expect(screen.getByText(/Download original/)).toBeInTheDocument()
    const urls = (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map(c => String(c[0]))
    expect(urls).toEqual([expect.stringContaining('/api/file-office-deck')])
  })

  it('says the draw failed, above the text preview, when the bytes route errors', async () => {
    stubByUrl({
      '/api/file-office-deck': { ok: false, status: 503, body: { code: 'file_busy' } },
      '/api/file-office-preview': { body: { text: 'Introduction', truncated: false } },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    expect(await screen.findByText('Introduction', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.getByTestId('office-doc-draw-failed')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('draws a .docx with its own zoom row', async () => {
    docRender.impl = async () => stubViewer()
    globalThis.fetch = vi.fn(() => Promise.resolve({
      ok: true, status: 200, arrayBuffer: () => Promise.resolve(new ArrayBuffer(4)), json: () => Promise.resolve({}),
    } as unknown as Response)) as unknown as typeof fetch
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/report.docx" />)
    // Chain: the bytes query, the lazy import of officeDocRender, the mount, then a state update.
    expect(await screen.findByTestId('office-doc-zoom', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.getByRole('slider', { name: 'Zoom' })).toBeInTheDocument()
    expect(screen.getByText('100%')).toBeInTheDocument()
  })

  it('says why, with no Retry, when the screen could not read the file whole (422 unreadable_deck)', async () => {
    stubByUrl({
      '/api/file-office-deck': { ok: false, status: 422, body: { code: 'unreadable_deck' } },
      '/api/file-office-preview': { body: { text: 'Introduction', truncated: false } },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    expect(await screen.findByText('Introduction', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.getByTestId('office-doc-unreadable')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
  })

  it('shows the text preview with no notice when the route answers 404, as in a relayed pane', async () => {
    stubByUrl({
      '/api/file-office-deck': { ok: false, status: 404, body: {} },
      '/api/file-office-preview': { body: { text: 'Introduction', truncated: false } },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    expect(await screen.findByText('Introduction', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.queryByTestId('office-doc-draw-failed')).toBeNull()
  })

  it('says why under a notice, above the redacted text preview, when the screen refuses a .docx', async () => {
    docRender.impl = async () => stubViewer()
    stubByUrl({
      '/api/file-office-deck': { ok: false, status: 403, body: { code: 'content_redacted' } },
      '/api/file-office-preview': { body: { text: 'Introduction', truncated: false } },
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    expect(await screen.findByText('Introduction', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.queryByTestId('office-doc-preview')).toBeNull()
    expect(screen.queryByTestId('office-doc-draw-failed')).toBeNull()
  })

  it('keeps the flat text preview when the response carries no slides', async () => {
    // The .docx path, and any backend that predates `slides`: same body,
    // same <pre>, no notice about slides.
    stubPreview({ text: 'Introduction\nBody', truncated: false })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByText(/Introduction/)).toBeInTheDocument()
    }, { timeout: 5000 })
    expect(screen.queryByTestId('office-slide-outline')).toBeNull()
    expect(screen.queryByText(/Text outline only/)).toBeNull()
  })

  it('makes the preview scroll container keyboard-focusable', async () => {
    // Long documents must stay readable past the fold without a pointer —
    // the scroll region carries tabIndex=0 and an accessible name.
    stubPreview({ text: 'Some document text', truncated: false })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/quarterly-report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByText('Some document text')).toBeInTheDocument()
    }, { timeout: 5000 })
    const region = screen.getByRole('region', { name: 'quarterly-report.docx' })
    expect(region).toHaveAttribute('tabindex', '0')
  })

  it('falls back to the download card when /api/file-office-preview returns 415', async () => {
    // Server-side safety net: if the backend rejects a nominally previewable
    // extension (list drift, direct API), the component MUST render the
    // full-size download card — never block the user from getting the file.
    stubPreview({ error: 'unsupported format for inline preview' }, false, 415)
    renderWithQuery(<OfficeViewer filePath="/home/user/reports/report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByText('report.docx')).toBeInTheDocument()
    }, { timeout: 5000 })
    expect(screen.getByText('Download')).toBeInTheDocument()
    expect(screen.getByText(/Preview isn't available for this file/i)).toBeInTheDocument()
  })

  it('renders the download card for never-previewable extensions without fetching', async () => {
    // Known-unsupported formats (.xls/.doc/.odt…) short-circuit client-side:
    // no fetch, no "Loading preview…" flash for a guaranteed 415.
    const fetchSpy = vi.fn()
    globalThis.fetch = fetchSpy as unknown as typeof fetch
    renderWithQuery(<OfficeViewer filePath="/home/user/reports/legacy.xls" />)
    await waitFor(() => {
      expect(screen.getByText('legacy.xls')).toBeInTheDocument()
    })
    expect(screen.getByText('Download')).toBeInTheDocument()
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('falls back to the download card when the fetch itself throws', async () => {
    globalThis.fetch = vi.fn(() => Promise.reject(new TypeError('Failed to fetch'))) as unknown as typeof fetch
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/quarterly-report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByText('quarterly-report.docx')).toBeInTheDocument()
    }, { timeout: 5000 })
    expect(screen.getByText('Download')).toBeInTheDocument()
  })

  it('falls back to the download card when extraction returns empty text', async () => {
    // doc_parser returns "" for both a blank document and a parse failure —
    // the frontend treats empty text as "no preview" and shows the card.
    stubPreview({ text: '', truncated: false })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/blank.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByText('blank.docx')).toBeInTheDocument()
    }, { timeout: 5000 })
    expect(screen.getByText('Download')).toBeInTheDocument()
  })

  it('renders the truncation notice in the pinned footer when the backend flags truncation', async () => {
    stubPreview({
      text: 'A very long document that would keep going...',
      truncated: true,
    })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/huge-report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByText(/Preview shows only the beginning/i)).toBeInTheDocument()
    }, { timeout: 5000 })
  })

  it('extracts the basename from a Windows path with backslash separators', async () => {
    // Kiro Crew ships native on Windows where filePath arrives as
    // C:\Users\...\report.docx. A `/`-only split would surface the whole
    // path — split on BOTH separators to match MarkdownRenderer.
    stubPreview({}, false, 415)  // force fallback so the download card is visible
    renderWithQuery(<OfficeViewer filePath="C:\\Users\\harpreet\\Documents\\report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByText('report.docx')).toBeInTheDocument()
    }, { timeout: 5000 })
    expect(screen.queryByText(/C:\\Users/)).not.toBeInTheDocument()
  })

  describe('open with default app', () => {
    const revealPath = vi.mocked(api.revealPath)
    const copy = vi.mocked(copyToClipboard)
    let alertSpy: ReturnType<typeof vi.spyOn>

    beforeEach(() => {
      revealPath.mockReset()
      copy.mockReset()
      copy.mockResolvedValue(true)
      alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})
    })

    it('leads the download card with Open, and keeps Download beside it', async () => {
      // Card state: the format has no preview, so the file can only be reached
      // by handing it to its application or by downloading a copy.
      stubPreview({}, false, 415)
      revealPath.mockResolvedValue({ ok: true })
      renderWithQuery(<OfficeViewer filePath="/home/user/docs/legacy.doc" />)
      const open = await screen.findByRole('button', { name: /open with default app/i })
      fireEvent.click(open)
      // The EXISTING file, not a second copy in ~/Downloads.
      await waitFor(() => expect(revealPath).toHaveBeenCalledWith('/home/user/docs/legacy.doc', 'open'))
      // Download stays available for the user who wants their own copy anyway.
      expect(screen.getByRole('link', { name: /legacy\.doc/i })).toBeInTheDocument()
    })

    it('offers the same action under the plaintext preview', async () => {
      // Preview state: the extracted text is not the document — its formatting,
      // images and layout are only in the real file.
      stubPreview({ text: 'Introduction\n\nBody.', truncated: false })
      revealPath.mockResolvedValue({ ok: true })
      renderWithQuery(<OfficeViewer filePath="/home/user/docs/quarterly-report.docx" />)
      // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
      fireEvent.click(await screen.findByRole('button', { name: /open with default app/i }, {}, { timeout: 5000 }))
      // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
      await waitFor(() => expect(revealPath).toHaveBeenCalledWith('/home/user/docs/quarterly-report.docx', 'open'), { timeout: 5000 })
      expect(screen.getByText(/Download original/i)).toBeInTheDocument()
    })

    it('actually writes the clipboard when the gateway degrades to a copy', async () => {
      // The regression this locks: announcing "path copied" while the clipboard
      // is untouched makes the user paste whatever was there before. Only
      // `revealOrOpen` performs the write, so the button must route through it
      // rather than calling `api.revealPath` (side-effect-free) on its own.
      stubPreview({}, false, 415)
      revealPath.mockResolvedValue({ ok: true, copy: '/srv/agent/report.doc' })
      renderWithQuery(<OfficeViewer filePath="/srv/agent/report.doc" />)
      fireEvent.click(await screen.findByRole('button', { name: /open with default app/i }))
      await waitFor(() => expect(copy).toHaveBeenCalledWith('/srv/agent/report.doc'))
    })

    it('says the path was copied instead, rather than relabelling Open', async () => {
      // Same host as above: the open became a clipboard copy. The card says so
      // in its notice; the button keeps naming the action it offers, since a
      // button reading "Path copied" looks like the copy is what it does.
      stubPreview({}, false, 415)
      revealPath.mockResolvedValue({ ok: true, copy: '/srv/agent/report.doc' })
      renderWithQuery(<OfficeViewer filePath="/srv/agent/report.doc" />)
      fireEvent.click(await screen.findByRole('button', { name: /open with default app/i }))
      const notice = await screen.findByTestId('office-card-open-error')
      expect(notice).toHaveTextContent(i18nT('components.filePathMenu.reveal_copied_instead'))
      expect(screen.getByRole('button', { name: /open with default app/i })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /path copied/i })).not.toBeInTheDocument()
    })

    it('hides Open on a direct-local session whose gateway host has no desktop launcher', async () => {
      // The headless host a browser behind an `ssh -L` tunnel reaches: it reads
      // as direct-local, but `/api/reveal` can only answer a clipboard copy
      // there, so Download is the action, as on a remote session.
      brandingEnv.desktopLauncher = false
      stubPreview({}, false, 415)
      renderWithQuery(<OfficeViewer filePath="/srv/agent/report.doc" />)
      const download = await screen.findByRole('link', { name: /report\.doc/i })
      expect(download.className).toContain('bg-accent')
      expect(screen.queryByRole('button', { name: /open with default app/i })).not.toBeInTheDocument()
    })

    it('leads the hint with Open when Open is the action', async () => {
      // The hint is the card's only instruction: pointing a local user at
      // Download points them at the duplicate-file divergence this card exists
      // to avoid.
      stubPreview({}, false, 415)
      renderWithQuery(<OfficeViewer filePath="/home/user/docs/legacy.doc" />)
      expect(await screen.findByText(/Open it in its app/i)).toBeInTheDocument()
      expect(screen.queryByText(/Download to open in Word/i)).not.toBeInTheDocument()
    })

    it('keeps the Download wording on a remote session, where Download is the action', async () => {
      brandingEnv.directLocal = false
      stubPreview({}, false, 415)
      renderWithQuery(<OfficeViewer filePath="/srv/agent/report.doc" />)
      expect(await screen.findByText(/Download to open in Word/i)).toBeInTheDocument()
      expect(screen.queryByText(/Open it in its app/i)).not.toBeInTheDocument()
    })

    it('translates a policy refusal instead of leaking the server string', async () => {
      // A sensitive path (SEL guard) answers 403. Raw backend prose is English
      // on a 13-locale UI, so the shared funnel maps it to a catalog key.
      stubPreview({}, false, 415)
      revealPath.mockRejectedValue(new ApiError(403, 'access denied to /home/user/private'))
      renderWithQuery(<OfficeViewer filePath="/home/user/private/notes.doc" />)
      fireEvent.click(await screen.findByRole('button', { name: /open with default app/i }))
      // Rendered in place on the card through the shared ErrorNotice (the
      // card has a render context, so no blocking alert()); the raw server
      // prose never reaches it.
      const notice = await screen.findByTestId('office-card-open-error')
      expect(notice).toHaveAttribute('role', 'alert')
      expect(notice).toHaveTextContent(/protected/i)
      expect(notice).not.toHaveTextContent('access denied')
      expect(alertSpy).not.toHaveBeenCalled()
    })

    it('hides Open on a remote session and promotes Download instead', async () => {
      // No desktop to open on: the document would open on the gateway machine,
      // which nobody is looking at. Download is the only action that works, so
      // it takes the primary styling back rather than sitting beside a dead
      // button.
      brandingEnv.directLocal = false
      stubPreview({}, false, 415)
      renderWithQuery(<OfficeViewer filePath="/srv/agent/report.doc" />)
      const download = await screen.findByRole('link', { name: /report\.doc/i })
      expect(download.className).toContain('bg-accent')
      expect(screen.queryByRole('button', { name: /open with default app/i })).not.toBeInTheDocument()
    })

    it('hides Open when the gateway runs Windows', async () => {
      // files.py degrades an `open` to a clipboard copy there, so every other
      // Open surface suppresses the row; this card must not be the exception.
      platformEnv.value = 'windows'
      stubPreview({}, false, 415)
      renderWithQuery(<OfficeViewer filePath="C:\\Users\\dev\\report.doc" />)
      await screen.findByRole('link', { name: /report\.doc/i })
      expect(screen.queryByRole('button', { name: /open with default app/i })).not.toBeInTheDocument()
    })
  })
})

describe('SheetViewer', () => {
  const payload = {
    sheets: [
      {
        name: 'DCF',
        rows: [['Revenue', 1000, '=B1*1.1'], ['Margin', 0.42, null]],
        truncated_rows: false,
        truncated_cols: false,
      },
      {
        name: 'Assumptions',
        rows: [['WACC', 0.09]],
        truncated_rows: true,
        truncated_cols: false,
      },
    ],
    total_sheets: 2,
    truncated_sheets: false,
  }

  afterEach(() => { vi.unstubAllGlobals() })

  const stubFetch = (impl: () => Promise<unknown>) => {
    vi.stubGlobal('fetch', vi.fn(impl))
  }

  it('renders the first sheet as a grid with column letters and row numbers', async () => {
    stubFetch(async () => ({ ok: true, json: async () => payload }))
    renderWithQuery(<SheetViewer filePath="/ws/outbox/model.xlsx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    expect(await screen.findByText('Revenue', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.getByText('1000')).toBeInTheDocument()
    // Column-letter header and row-number gutter make it read as a spreadsheet.
    expect(screen.getByRole('columnheader', { name: 'A' })).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'C' })).toBeInTheDocument()
    expect(screen.getByRole('rowheader', { name: '2' })).toBeInTheDocument()
    // Formula cell with no cached value shows the formula source.
    expect(screen.getByText('=B1*1.1')).toBeInTheDocument()
  })

  it('switches sheets via the sheet buttons and shows the truncation notice', async () => {
    stubFetch(async () => ({ ok: true, json: async () => payload }))
    renderWithQuery(<SheetViewer filePath="/ws/outbox/model.xlsx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    const tab = await screen.findByRole('radio', { name: 'Assumptions' }, {}, { timeout: 5000 })
    fireEvent.click(tab)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    expect(await screen.findByText('WACC', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.getByText(/Showing first 1 rows/)).toBeInTheDocument()
  })

  it('groups the row and sheet counts in the truncation notice', async () => {
    const big = {
      sheets: [{ name: 'Log', rows: Array.from({ length: 1000 }, (_, i) => [i]), truncated_rows: true, truncated_cols: false }],
      total_sheets: 1200,
      truncated_sheets: true,
    }
    stubFetch(async () => ({ ok: true, json: async () => big }))
    renderWithQuery(<SheetViewer filePath="/ws/outbox/log.xlsx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    expect(await screen.findByText(/Showing first 1,000 rows/, {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.getByText(/Showing 1 of 1,200 sheets/)).toBeInTheDocument()
  })

  it('explains formula cells when the gateway marks a cell with no stored value', async () => {
    const marked = { ...payload, sheets: [{ ...payload.sheets[0], formula_cells: [[0, 2]] }, payload.sheets[1]] }
    stubFetch(async () => ({ ok: true, json: async () => marked }))
    renderWithQuery(<SheetViewer filePath="/ws/outbox/model.xlsx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await screen.findByText('Revenue', {}, { timeout: 5000 })
    expect(screen.getByText(/Some formula cells have no stored value/)).toBeInTheDocument()
    expect(screen.getByText('=B1*1.1')).toHaveClass('italic')
  })

  it('shows no formula note for a text cell that only starts with "="', async () => {
    // A label such as "=Cs/(Cs + Ce)" is text, and the gateway lists no formula cell.
    const text = { sheets: [{ name: 'Notes', rows: [['=Cs/(Cs + Ce)', '=']], truncated_rows: false, truncated_cols: false, formula_cells: [] }], total_sheets: 1, truncated_sheets: false }
    stubFetch(async () => ({ ok: true, json: async () => text }))
    renderWithQuery(<SheetViewer filePath="/ws/outbox/notes.xlsx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    expect(await screen.findByText('=Cs/(Cs + Ce)', {}, { timeout: 5000 })).not.toHaveClass('italic')
    expect(screen.queryByText(/Some formula cells have no stored value/)).toBeNull()
  })

  it('draws the workbook in the browser and skips the grid when the viewer opens it', async () => {
    docRender.impl = async () => stubViewer()
    stubFetch(async () => ({ ok: true, arrayBuffer: async () => new ArrayBuffer(4), json: async () => payload }))
    renderWithQuery(<SheetViewer filePath="/ws/outbox/model.xlsx" />)
    // Chain: the bytes query, the lazy import of officeDocRender, the mount, then a state update.
    await waitFor(() => expect(screen.getByTestId('office-doc-preview')).not.toHaveClass('invisible'), { timeout: 5000 })
    const urls = vi.mocked(fetch).mock.calls.map(c => String(c[0]))
    expect(urls.some(u => u.includes('/api/file-office-deck'))).toBe(true)
    expect(urls.some(u => u.includes('/api/file-sheet'))).toBe(false)
    expect(screen.queryByText('Revenue')).toBeNull()
  })

  it('requests /api/file-sheet with the encoded file path', async () => {
    stubFetch(async () => ({ ok: true, json: async () => payload }))
    renderWithQuery(<SheetViewer filePath="/ws/out box/model.xlsx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await screen.findByText('Revenue', {}, { timeout: 5000 })
    expect(vi.mocked(fetch)).toHaveBeenCalledWith(
      '/api/file-sheet?path=' + encodeURIComponent('/ws/out box/model.xlsx'),
      expect.anything(),
    )
  })

  it('degrades to the download card with a sheet-specific failure banner when the endpoint fails', async () => {
    // 422 = parse failure; the viewer must never be worse than the card it replaced,
    // and the banner must not claim xlsx can never preview inline.
    stubFetch(async () => ({ ok: false, status: 422, json: async () => ({ error: 'cannot parse workbook' }) }))
    // Fallback card renders OfficeViewer, which calls useQuery — needs the provider.
    renderWithQuery(<SheetViewer filePath="/ws/outbox/model.xlsx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    expect(await screen.findByText('model.xlsx', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.getByText(/Preview failed/)).toBeInTheDocument()
    const link = screen.getByRole('link', { name: /model\.xlsx/i })
    expect(link).toHaveAttribute('href', expect.stringContaining('/api/file-download?path='))
  })

  it('degrades to the download card when fetch itself rejects', async () => {
    stubFetch(async () => { throw new Error('network down') })
    renderWithQuery(<SheetViewer filePath="/ws/outbox/model.xlsx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    expect(await screen.findByRole('link', { name: /model\.xlsx/i }, {}, { timeout: 5000 })).toBeInTheDocument()
  })

  it('shows the empty-sheet notice for a workbook with no populated cells', async () => {
    stubFetch(async () => ({
      ok: true,
      json: async () => ({
        sheets: [{ name: 'Sheet1', rows: [], truncated_rows: false, total_rows: null, truncated_cols: false }],
        total_sheets: 1,
        truncated_sheets: false,
      }),
    }))
    renderWithQuery(<SheetViewer filePath="/ws/outbox/empty.xlsx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    expect(await screen.findByText('Empty sheet', {}, { timeout: 5000 })).toBeInTheDocument()
  })
})

describe('columnLetter', () => {
  it('maps 0-based indices to spreadsheet letters across the AA boundary', () => {
    expect(columnLetter(0)).toBe('A')
    expect(columnLetter(25)).toBe('Z')
    expect(columnLetter(26)).toBe('AA')
    expect(columnLetter(51)).toBe('AZ')
    expect(columnLetter(52)).toBe('BA')
    expect(columnLetter(701)).toBe('ZZ')
    expect(columnLetter(702)).toBe('AAA')
  })
})

/* ── OfficeViewer: the structured (format=blocks) preview ──────────────────
 *
 * The component asks for blocks first and falls back to text, so these tests
 * answer per-URL rather than with one body: which of the two shapes came back
 * IS the thing under test. What is pinned is the block→element contract the
 * backend's payload is rendered through, the text fallback, and the one
 * property the slide fold has to keep — a closed fold contributes no text nodes,
 * so a find never reports a match the reader cannot see. */
describe('OfficeViewer structured blocks', () => {
  const realFetch = globalThis.fetch
  let urls: string[] = []

  /** Answer /api/file-office-preview by whether it asked for blocks or text. */
  function stubByFormat(
    blocks: unknown[] | null,
    text: { text?: string; truncated?: boolean } | null,
  ) {
    urls = []
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input)
      // The browser draw asks /api/file-office-deck first; this stub answers it
      // without bytes, so the panel falls back to the preview these tests read.
      if (url.includes('/api/file-office-preview')) urls.push(url)
      const wantsBlocks = url.includes('format=blocks')
      const body = wantsBlocks ? { blocks: blocks ?? [], truncated: false } : (text ?? {})
      return Promise.resolve({
        ok: wantsBlocks ? blocks !== null : text !== null,
        status: 200,
        json: () => Promise.resolve(body),
      } as unknown as Response)
    }) as unknown as typeof fetch
  }

  afterEach(() => {
    globalThis.fetch = realFetch
    vi.restoreAllMocks()
  })

  it('asks for blocks before text', async () => {
    stubByFormat([{ type: 'paragraph', runs: [{ text: 'Body copy.' }] }], null)
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/report.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('Body copy.')).toBeInTheDocument(), { timeout: 5000 })
    expect(urls[0]).toContain('format=blocks')
    // Blocks came back non-empty, so the text request is never made.
    expect(urls).toHaveLength(1)
  })

  it('renders headings at their document level', async () => {
    stubByFormat([
      { type: 'heading', level: 1, text: 'Quarterly report' },
      { type: 'heading', level: 3, text: 'Regional detail' },
    ], null)
    const { container } = renderWithQuery(<OfficeViewer filePath="/home/user/docs/r.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('Quarterly report')).toBeInTheDocument(), { timeout: 5000 })
    expect(container.querySelector('h1')?.textContent).toBe('Quarterly report')
    expect(container.querySelector('h3')?.textContent).toBe('Regional detail')
  })

  it('clamps a deeper heading level to h6 rather than emitting an invalid tag', async () => {
    // .docx can nominally carry Heading7; HTML stops at h6.
    stubByFormat([{ type: 'heading', level: 9, text: 'Deep' }], null)
    const { container } = renderWithQuery(<OfficeViewer filePath="/home/user/docs/r.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('Deep')).toBeInTheDocument(), { timeout: 5000 })
    expect(container.querySelector('h6')?.textContent).toBe('Deep')
    expect(container.querySelector('h7')).toBeNull()
  })

  it('renders bold and italic runs as strong and em', async () => {
    stubByFormat([{
      type: 'paragraph',
      runs: [
        { text: 'plain ' },
        { text: 'strong', bold: true },
        { text: 'slanted', italic: true },
      ],
    }], null)
    const { container } = renderWithQuery(<OfficeViewer filePath="/home/user/docs/r.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('strong')).toBeInTheDocument(), { timeout: 5000 })
    expect(container.querySelector('strong')?.textContent).toBe('strong')
    expect(container.querySelector('em')?.textContent).toBe('slanted')
  })


  it('keeps BOTH marks on a run that is bold and italic', async () => {
    // An either/or chain rendered a bold-italic run as bold only; the italic
    // silently vanished. The two flags are independent and nest.
    stubByFormat([{
      type: 'paragraph',
      runs: [{ text: 'both', bold: true, italic: true }],
    }], null)
    const { container } = renderWithQuery(<OfficeViewer filePath="/home/user/docs/r.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('both')).toBeInTheDocument(), { timeout: 5000 })
    expect(container.querySelector('strong em')?.textContent).toBe('both')
  })
  it('renders an ordered list as ol and an unordered one as ul', async () => {
    stubByFormat([
      { type: 'list', ordered: true, items: ['first', 'second'] },
      { type: 'list', ordered: false, items: ['dot'] },
    ], null)
    const { container } = renderWithQuery(<OfficeViewer filePath="/home/user/docs/r.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('first')).toBeInTheDocument(), { timeout: 5000 })
    expect(container.querySelectorAll('ol > li')).toHaveLength(2)
    expect(container.querySelectorAll('ul > li')).toHaveLength(1)
  })

  it('renders a table with its first row as the header', async () => {
    // A table inside a report or a deck is written with a header row, unlike a
    // spreadsheet's row 1 — which is why SheetViewer does the opposite.
    stubByFormat([
      { type: 'table', rows: [['Region', 'Total'], ['EU', '12']] },
    ], null)
    const { container } = renderWithQuery(<OfficeViewer filePath="/home/user/docs/r.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('Region')).toBeInTheDocument(), { timeout: 5000 })
    expect([...container.querySelectorAll('th')].map(e => e.textContent)).toEqual(['Region', 'Total'])
    expect([...container.querySelectorAll('td')].map(e => e.textContent)).toEqual(['EU', '12'])
  })

  it('reports a column trim at the table, not as a document-level truncation', async () => {
    // The pinned bar says "only the beginning of this document", which describes
    // running out of budget part-way through. A table that lost its right-hand
    // columns is otherwise complete, so saying the first about the second sends
    // the reader looking for missing pages.
    stubByFormat([
      { type: 'table', rows: [['Region', 'Total']], truncated_cols: true },
    ], null)
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/wide.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('Region')).toBeInTheDocument(), { timeout: 5000 })
    expect(screen.getByTestId('office-table-cols-truncated')).toBeInTheDocument()
    expect(screen.getByText('Additional columns not shown')).toBeInTheDocument()
    expect(screen.queryByText(/only the beginning of this document/i)).toBeNull()
  })

  it('shows no column-trim notice on a table that kept every column', async () => {
    stubByFormat([
      { type: 'table', rows: [['Region', 'Total']], truncated_cols: false },
    ], null)
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/narrow.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('Region')).toBeInTheDocument(), { timeout: 5000 })
    expect(screen.queryByTestId('office-table-cols-truncated')).toBeNull()
  })

  /** `hidden` px of table beyond the right edge of a 320px scroller. jsdom does
   *  no layout, so the geometry the scroller reads is stubbed. */
  function stubTableGeometry(hidden: number) {
    const proto = window.HTMLElement.prototype
    vi.spyOn(proto, 'clientWidth', 'get').mockReturnValue(320)
    vi.spyOn(proto, 'scrollWidth', 'get').mockReturnValue(320 + hidden)
    vi.spyOn(proto, 'scrollLeft', 'get').mockReturnValue(0)
  }

  const WIDE_TABLE = { type: 'table', rows: [['Region', 'Owner', 'Total'], ['EU', 'Platform team', '12']] }

  it('makes a clipped document table, whose cells hold nothing focusable, a named Tab stop', async () => {
    // Cells are plain text, so without its own stop the scroller is unnamed,
    // or skipped by an engine that does not focus scrollers itself.
    stubTableGeometry(240)
    stubByFormat([WIDE_TABLE], null)
    // The scroller's edges are first measured on the observer's first delivery.
    installInitialResizeObserver()
    onTestFinished(() => { vi.unstubAllGlobals() })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/wide.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    const region = await screen.findByRole('region', { name: 'Table' }, {}, { timeout: 5000 })
    expect(region).toHaveAttribute('tabindex', '0')
    expect(region.querySelector('table')).not.toBeNull()
    // The real key path: one Tab from the stop before the table -- the
    // document's own scroll region, which scrolls only vertically -- lands on it.
    const user = userEvent.setup()
    screen.getByRole('region', { name: 'wide.docx' }).focus()
    await user.tab()
    expect(region).toHaveFocus()
  })

  it('leaves a document table that fits out of the Tab order', async () => {
    stubTableGeometry(0)
    stubByFormat([WIDE_TABLE], null)
    const { container } = renderWithQuery(<OfficeViewer filePath="/home/user/docs/wide.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('Region')).toBeInTheDocument(), { timeout: 5000 })
    const scroller = container.querySelector('table')!.parentElement!
    expect(scroller).not.toHaveAttribute('tabindex')
    expect(scroller).not.toHaveAttribute('role')
    expect(scroller).not.toHaveAttribute('aria-label')
    expect(screen.queryByRole('region', { name: 'Table' })).toBeNull()
  })

  it('skips a block type this build does not know', async () => {
    // Older bundle, newer backend: an unknown block is dropped, never rendered
    // as raw JSON.
    stubByFormat([
      { type: 'sparkline', points: [1, 2, 3] },
      { type: 'paragraph', runs: [{ text: 'still here' }] },
    ], null)
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/r.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('still here')).toBeInTheDocument(), { timeout: 5000 })
    expect(screen.queryByText(/sparkline/)).toBeNull()
  })

  it('marks the text fallback as plain text so a flattened table is not mistaken for the file', async () => {
    // Without this the reader cannot tell a document that never had a table from
    // one whose table the preview dropped.
    stubByFormat([], { text: 'Region\tSignups\nEMEA\t4,182', truncated: false })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/odd.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByTestId('office-plain-text-notice')).toBeInTheDocument()
    }, { timeout: 5000 })
    expect(screen.getByText(/headings, lists and tables lost their layout/i)).toBeInTheDocument()
  })

  it('shows no plain-text marker when the structured blocks did render', async () => {
    // The complement: the marker must not appear on a successful structured
    // render, or it would claim a loss that did not happen.
    stubByFormat([{ type: 'heading', level: 1, text: 'Quarterly report' }], null)
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/r.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByText('Quarterly report')).toBeInTheDocument()
    }, { timeout: 5000 })
    expect(screen.queryByTestId('office-plain-text-notice')).toBeNull()
  })

  it('falls back to the text preview when blocks comes back empty', async () => {
    // A container the structured extractor could not read. The flat extractor
    // sometimes still gets something out of the same file, so this is what keeps
    // the preview never worse than before.
    stubByFormat([], { text: 'Flat text still available', truncated: false })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/odd.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('Flat text still available')).toBeInTheDocument(), { timeout: 5000 })
    expect(urls[0]).toContain('format=blocks')
    expect(urls[1]).not.toContain('format=blocks')
  })

  it('never asks a .pptx for structured blocks and shows no plain-text marker', async () => {
    // The structured (blocks) extractor covers .docx only. A .pptx must never
    // request format=blocks, and must never show the banner that says its
    // "headings, lists and tables lost their layout" -- they were never going
    // to be extracted structurally. (A .pptx now routes through the slide
    // renderer first, which falls back to this text view; OfficeSlidesRenderer's
    // own tests cover that path, so this test drives the text view directly.)
    stubByFormat(null, { text: 'Slide one. Slide two.', truncated: false })
    // A .pptx that reaches the text view (LibreOffice unavailable / degraded)
    // renders as flat text with no structured request or banner.
    renderWithQuery(<OfficeViewer filePath="/home/user/decks/review.pptx" />)
    await waitFor(() => expect(screen.getByText('Slide one. Slide two.')).toBeInTheDocument())
    expect(urls.some(u => u.includes('format=blocks'))).toBe(false)
    expect(screen.queryByTestId('office-plain-text-notice')).toBeNull()
  })

  it('falls through to the text preview when the blocks request itself fails', async () => {
    // A .docx made exactly one text request before structure existed. The
    // blocks request is an addition in front of it, so a failure there must
    // leave the reader with what they always had -- the text preview -- and
    // not skip straight to the download card.
    stubByFormat(null, { text: 'Body text survives.', truncated: false })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/odd.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => {
      expect(screen.getByText('Body text survives.')).toBeInTheDocument()
    }, { timeout: 5000 })
    expect(urls.filter(u => !u.includes('format=blocks'))).toHaveLength(1)
  })

  it('falls back to the download card when both shapes come back empty', async () => {
    stubByFormat([], { text: '', truncated: false })
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/blank.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('blank.docx')).toBeInTheDocument(), { timeout: 5000 })
    expect(screen.getByText('Download')).toBeInTheDocument()
  })

  it('keeps the compact download affordance and the truncation notice with blocks', async () => {
    urls = []
    globalThis.fetch = vi.fn(() =>
      Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({
          blocks: [{ type: 'paragraph', runs: [{ text: 'Body.' }] }],
          truncated: true,
        }),
      } as unknown as Response),
    ) as unknown as typeof fetch
    renderWithQuery(<OfficeViewer filePath="/home/user/docs/huge.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('Body.')).toBeInTheDocument(), { timeout: 5000 })
    expect(screen.getByText('Download original')).toBeInTheDocument()
    expect(screen.getByText(/Preview shows only the beginning/i)).toBeInTheDocument()
  })

  it('renders block text as ordinary text nodes, not inside a pre', async () => {
    // The panel's find walks text nodes; a <pre> was fine for one blob, but the
    // structured render must not smuggle the document back into one.
    stubByFormat([{ type: 'heading', level: 2, text: 'Findable heading' }], null)
    const { container } = renderWithQuery(<OfficeViewer filePath="/home/user/docs/r.docx" />)
    // Chain: the bytes query for the browser draw, then the fallback preview's own fetch.
    await waitFor(() => expect(screen.getByText('Findable heading')).toBeInTheDocument(), { timeout: 5000 })
    expect(container.querySelector('pre')).toBeNull()
  })
})

